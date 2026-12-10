"""Tests for the daemon's resource cost: how many tmux processes a topology
poll forks, how many times a poll runs across connections, and the failure
modes that make it worse.

These are deliberately about *cost* rather than about what a message
contains -- test_daemon.py and test_daemon_extended.py already cover the
parsing and the wire format. What is asserted here is the shape that keeps
a phone client's polling from turning into a process/fork storm on the
machine running tmux.
"""

try:    # isolation from the real trustmux state and tmux: before anything else
    from . import _isolation  # noqa: F401
except ImportError:    # discover -s tests: imported top-level
    import _isolation  # noqa: F401
import asyncio
import json
import sys
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parent.parent))
import trustmux._daemon as bm


def _clear_sessions():
    bm._sessions.clear()


# ---------------------------------------------------------------------------
# One fork per topology poll, not 2 + S + S*W
# ---------------------------------------------------------------------------

# What `tmux list-panes -a` answers when asked for the combined field set:
# every field a session/window/pane entry needs, so one call builds the whole
# tree. Columns: pane_id, pane_index, pane_active, pane_current_command,
# pane_pid, pane_dead, allow-set-title, pane_title, session_id, session_name,
# session_attached, window_id, window_index, window_name, window_active,
# window_bell_flag, window_activity_flag, window_silence_flag,
# window_zoomed_flag, and the four @agent_* options.
_COMBINED = ("#{pane_id}\t#{pane_index}\t#{pane_active}"
             "\t#{pane_current_command}\t#{pane_pid}\t#{pane_dead}"
             "\t#{allow-set-title}\t#{pane_title}"
             "\t#{session_id}\t#{session_name}\t#{session_attached}"
             "\t#{window_id}\t#{window_index}\t#{window_name}"
             "\t#{window_active}\t#{window_bell_flag}"
             "\t#{window_activity_flag}\t#{window_silence_flag}"
             "\t#{window_zoomed_flag}"
             "\t#{@agent}\t#{@agent_state}\t#{@agent_since}"
             "\t#{@agent_detail}")


class TestTopologyIsOneTmuxCall(unittest.TestCase):
    """The topology tree is assembled from a single `tmux list-panes -a`.

    The old shape called list-sessions, then list-windows per session, then
    list-panes per window: 2 + S + S*W forks every two seconds per
    connected client. Measured on a 6-session/21-window server that was 29
    forks and 70ms of subprocess work per poll, per connection.
    """

    def _run(self, output):
        calls = []

        def fake_tmux(*args):
            calls.append(args)
            return output

        with patch.object(bm, '_tmux', side_effect=fake_tmux):
            tree = bm.tmux_list_sessions()
        return tree, calls

    def _row(self, pane, session, window, **kw):
        """One list-panes -a row with every column filled in, in the order
        _TOPOLOGY_FMT asks for: the free-text columns go last so a tab in
        them cannot shift anything before them."""
        vals = {
            'pane_index': 0, 'pane_active': 1, 'command': 'bash',
            'pid': 1234, 'dead': 0, 'allow_set_title': 1,
            'session_name': 'sess', 'attached': 0,
            'window_index': 0, 'window_name': 'win', 'window_active': 1,
            'bell': 0, 'activity': 0, 'silence': 0, 'zoomed': 0,
            'agent': '', 'agent_state': '', 'agent_since': '',
            'agent_detail': '', 'title': '',
        }
        vals.update(kw)
        return bm._FIELD_SEP.join([
            pane, str(vals['pane_index']), str(vals['pane_active']),
            vals['command'], str(vals['pid']), str(vals['dead']),
            str(vals['allow_set_title']),
            session, vals['session_name'], str(vals['attached']),
            window, str(vals['window_index']), vals['window_name'],
            str(vals['window_active']), str(vals['bell']),
            str(vals['activity']), str(vals['silence']),
            str(vals['zoomed']),
            vals['agent'], vals['agent_state'], str(vals['agent_since']),
            vals['agent_detail'], vals['title'],
        ]) + "\n"

    def test_one_call_for_many_sessions_and_windows(self):
        out = (self._row('%0', '$0', '@0')
               + self._row('%1', '$0', '@1', pane_index=0)
               + self._row('%2', '$1', '@2')
               + self._row('%3', '$2', '@3'))
        tree, calls = self._run(out)
        self.assertEqual(len(calls), 1, f'expected 1 tmux call, got {calls}')
        self.assertEqual(calls[0][:2], ('list-panes', '-a'))
        self.assertEqual(len(tree), 3)

    def test_does_not_call_the_per_session_or_per_window_helpers(self):
        out = (self._row('%0', '$0', '@0') + self._row('%1', '$0', '@1'))
        with patch.object(bm, 'tmux_list_windows') as windows, \
             patch.object(bm, 'tmux_list_panes') as panes:
            self._run(out)
        windows.assert_not_called()
        panes.assert_not_called()

    def test_empty_server_is_one_call(self):
        tree, calls = self._run('')
        self.assertEqual(tree, [])
        self.assertEqual(len(calls), 1)

    def test_groups_panes_into_their_window_and_sessions(self):
        out = (self._row('%0', '$0', '@0', pane_index=0)
               + self._row('%1', '$0', '@0', pane_index=1)
               + self._row('%2', '$0', '@1')
               + self._row('%3', '$1', '@2'))
        tree, _ = self._run(out)
        self.assertEqual([s['id'] for s in tree], ['$0', '$1'])
        self.assertEqual([w['id'] for w in tree[0]['windows']], ['@0', '@1'])
        self.assertEqual([p['id'] for p in tree[0]['windows'][0]['panes']],
                         ['%0', '%1'])
        self.assertEqual([p['id'] for p in tree[0]['windows'][1]['panes']],
                         ['%2'])

    def test_window_order_follows_index_not_row_order(self):
        # tmux lists panes, not windows; a window whose first pane sorts
        # after a later window's must still come back in index order.
        out = (self._row('%0', '$0', '@1', window_index=1)
               + self._row('%1', '$0', '@0', window_index=0))
        tree, _ = self._run(out)
        self.assertEqual([w['index'] for w in tree[0]['windows']], [0, 1])

    def test_agent_state_rides_on_its_pane(self):
        out = (self._row('%0', '$0', '@0', agent='claude',
                         agent_state='blocked', agent_since='1700000000',
                         agent_detail='approve Bash: make test')
               + self._row('%1', '$0', '@0', pane_index=1))
        tree, _ = self._run(out)
        panes = tree[0]['windows'][0]['panes']
        self.assertEqual(panes[0]['agent'], {
            'agent': 'claude', 'state': 'blocked', 'since': 1700000000,
            'detail': 'approve Bash: make test',
        })
        self.assertIsNone(panes[1]['agent'])

    def test_unknown_agent_state_is_not_an_agent(self):
        out = self._row('%0', '$0', '@0', agent='claude', agent_state='bogus')
        tree, _ = self._run(out)
        self.assertIsNone(tree[0]['windows'][0]['panes'][0]['agent'])

    def test_window_alert_flags(self):
        out = self._row('%0', '$0', '@0', bell=1, silence=1, zoomed=0)
        tree, _ = self._run(out)
        w = tree[0]['windows'][0]
        self.assertEqual((w['bell'], w['activity'], w['silence'], w['zoomed']),
                         (True, False, True, False))

    def test_tab_in_title_does_not_shift_fields(self):
        # pane_title is program-controlled and may contain tabs; it is the
        # last column, so it must not shift the fields before it.
        out = self._row('%0', '$0', '@0', allow_set_title=0,
                        title='foo\tbar')
        tree, _ = self._run(out)
        pane = tree[0]['windows'][0]['panes'][0]
        self.assertEqual(pane['title'], 'foo\tbar')
        self.assertTrue(pane['named'])
        self.assertEqual(pane['id'], '%0')

    def test_tab_in_agent_detail_does_not_shift_the_title(self):
        out = self._row('%0', '$0', '@0', agent='claude',
                        agent_state='working', agent_detail='a\tb',
                        title='the title')
        tree, _ = self._run(out)
        pane = tree[0]['windows'][0]['panes'][0]
        # @agent_detail is sanitised on read (_agent_text), so the tab
        # becomes a space; the title after it stays intact either way.
        self.assertEqual(pane['agent']['detail'], 'a b')
        self.assertEqual(pane['title'], 'the title')

    def test_malformed_rows_are_skipped(self):
        out = 'garbage\n' + self._row('%0', '$0', '@0')
        tree, _ = self._run(out)
        self.assertEqual(len(tree[0]['windows'][0]['panes']), 1)

    def test_dead_pane_is_reported_dead(self):
        out = self._row('%0', '$0', '@0', dead=1)
        tree, _ = self._run(out)
        self.assertTrue(tree[0]['windows'][0]['panes'][0]['dead'])


class TestPerSessionHelpersStillWork(unittest.TestCase):
    """tmux_list_windows/tmux_list_panes stay public: the new_window handler
    still asks for one window's panes directly."""

    def test_list_panes_parses_a_single_window(self):
        out = '%0\t0\t1\tbash\t1234\t0\t0\tmain task\n'
        with patch.object(bm, '_tmux', return_value=out):
            panes = bm.tmux_list_panes('@0')
        self.assertEqual(panes[0]['id'], '%0')
        self.assertEqual(panes[0]['title'], 'main task')


# ---------------------------------------------------------------------------
# One poller for every connection, not one per connection
# ---------------------------------------------------------------------------

class TestTopologyBroadcast(unittest.TestCase):
    """The topology poll runs once per daemon, not once per WebSocket.

    Every connection used to own a _poll_topology task, so N open tabs meant
    N full trees and N sets of forks every two seconds.
    """

    def test_clients_register_and_unregister(self):
        hub = bm._TopologyHub()

        class FakeWs:
            def __init__(self):
                self.sent = []
                self._closed = False

            async def _send_wait(self, obj):
                self.sent.append(obj)

            def _is_open(self):
                return not self._closed

        a, b = FakeWs(), FakeWs()
        hub.add(a)
        hub.add(b)
        self.assertEqual(len(hub), 2)
        hub.discard(a)
        self.assertEqual(len(hub), 1)

    def test_one_poll_broadcasts_to_every_client(self):
        hub = bm._TopologyHub()
        sent = []

        class FakeWs:
            async def _send_wait(self, obj):
                sent.append(obj)

            def _is_open(self):
                return True

        def fake_list():
            return [{'id': '$0', 'name': 'a', 'attached': True, 'windows': []}]

        async def main():
            hub.add(FakeWs())
            hub.add(FakeWs())
            with patch.object(bm, 'tmux_list_sessions', new=fake_list):
                await hub._poll_once()
        asyncio.run(main())
        # Two clients, one tree: both got a 'sessions' message.
        self.assertEqual(len(sent), 2)
        self.assertEqual(sent[0]['type'], 'sessions')
        self.assertEqual(sent[1]['type'], 'sessions')

    def test_poll_once_runs_tmux_only_once_for_many_clients(self):
        hub = bm._TopologyHub()
        runs = []

        class FakeWs:
            async def _send_wait(self, obj):
                pass

            def _is_open(self):
                return True

        def fake_list():
            runs.append(1)
            return []

        async def main():
            for _ in range(5):
                hub.add(FakeWs())
            with patch.object(bm, 'tmux_list_sessions', new=fake_list):
                await hub._poll_once()
        asyncio.run(main())
        self.assertEqual(len(runs), 1)

    def test_unchanged_topology_is_not_resent(self):
        hub = bm._TopologyHub()
        sent = []

        class FakeWs:
            async def _send_wait(self, obj):
                sent.append(obj)

            def _is_open(self):
                return True

        tree = [{'id': '$0', 'name': 'a', 'attached': True, 'windows': []}]

        def fake_list():
            return tree

        async def main():
            hub.add(FakeWs())
            with patch.object(bm, 'tmux_list_sessions', new=fake_list):
                await hub._poll_once()
                await hub._poll_once()
        asyncio.run(main())
        self.assertEqual(len(sent), 1, 'second identical poll must be quiet')

    def test_changed_topology_is_resent(self):
        hub = bm._TopologyHub()
        sent = []
        state = {'n': 0}

        class FakeWs:
            async def _send_wait(self, obj):
                sent.append(obj)

            def _is_open(self):
                return True

        def fake_list():
            state['n'] += 1
            return [{'id': '$0', 'name': f's{state["n"]}', 'attached': True,
                     'windows': []}]

        async def main():
            hub.add(FakeWs())
            with patch.object(bm, 'tmux_list_sessions', new=fake_list):
                await hub._poll_once()
                await hub._poll_once()
        asyncio.run(main())
        self.assertEqual(len(sent), 2)

    def test_a_closed_client_is_dropped_not_written_to(self):
        hub = bm._TopologyHub()

        class DeadWs:
            def __init__(self):
                self.writes = 0

            async def _send_wait(self, obj):
                self.writes += 1

            def _is_open(self):
                return False

        dead = DeadWs()

        def fake_list():
            return [{'id': '$0', 'name': 'a', 'attached': True, 'windows': []}]

        async def main():
            hub.add(dead)
            with patch.object(bm, 'tmux_list_sessions', new=fake_list):
                await hub._poll_once()
        asyncio.run(main())
        self.assertEqual(dead.writes, 0)
        self.assertEqual(len(hub), 0)

    def test_poll_survives_a_failing_tmux(self):
        hub = bm._TopologyHub()

        class FakeWs:
            async def _send_wait(self, obj):
                pass

            def _is_open(self):
                return True

        def boom():
            raise FileNotFoundError('no tmux here')

        async def main():
            hub.add(FakeWs())
            with patch.object(bm, 'tmux_list_sessions', new=boom):
                await hub._poll_once()   # must not raise
        asyncio.run(main())


# ---------------------------------------------------------------------------
# _ControlClient must survive a long line
# ---------------------------------------------------------------------------

class TestControlClientLongLine(unittest.TestCase):
    """A capture whose joined line exceeds asyncio's default 64KiB stream
    limit must not kill the control client.

    Verified against real tmux: a 70KB logical line (a minified bundle, a
    base64 blob) captured with -J arrives as one 70KB line and raised
    ValueError('Separator is not found, and chunk exceed the limit') out of
    readline(), which the bare `except Exception` around the read loop
    swallowed -- stop()ing the client. The stream then fell back to two
    forks per tick and re-attached every _CM_BACKOFF seconds, forever.
    """

    def _client_with_reader(self):
        """A client whose stdout is a real StreamReader, built inside a loop
        (StreamReader binds to the running loop at construction)."""
        client = bm._ControlClient('$9')

        class FakeStdin:
            def write(self, b):
                pass

            async def drain(self):
                pass

        client._fake_stdin = FakeStdin()
        return client

    def _wire(self, client, terminated=None):
        # start() asks create_subprocess_exec for this limit; mirror what it
        # would have produced.
        reader = asyncio.StreamReader(limit=bm._CM_STREAM_LIMIT)
        client.proc = SimpleNamespace(
            stdout=reader, stdin=client._fake_stdin, returncode=None,
            terminate=lambda: (terminated.append(1) if terminated is not None
                               else None))
        return reader

    def test_reader_limit_allows_a_long_line(self):
        client = self._client_with_reader()

        async def main():
            reader = self._wire(client)
            # asyncio caps a line at StreamReader._limit; feed one well past
            # the default 65536 and require it comes back whole.
            reader.feed_data(b'%begin 1 1 1\n')
            reader.feed_data(b'A' * 200_000 + b'\n')
            reader.feed_data(b'%end 1 1 1\n')
            fut = asyncio.get_event_loop().create_future()
            client._pending.append(fut)
            task = asyncio.ensure_future(client._read_loop())
            result = await asyncio.wait_for(fut, 5)
            reader.feed_eof()          # let the read loop finish on its own
            await asyncio.wait_for(task, 5)
            return result

        result = asyncio.run(main())
        self.assertIsNotNone(result)
        self.assertEqual(len(result), 200_001)

    def test_the_default_limit_would_have_failed(self):
        """Guards the guard: without the raised limit this same input is the
        ValueError that used to kill the client."""
        async def main():
            reader = asyncio.StreamReader()   # default 64 KiB limit
            reader.feed_data(b'A' * 200_000 + b'\n')
            with self.assertRaises(ValueError):
                await reader.readline()
        asyncio.run(main())

    def test_long_line_does_not_kill_the_client(self):
        client = self._client_with_reader()
        terminated = []

        async def main():
            reader = self._wire(client, terminated)
            reader.feed_data(b'%begin 1 1 1\n' + b'B' * 200_000 + b'\n%end 1 1 1\n')
            fut = asyncio.get_event_loop().create_future()
            client._pending.append(fut)
            # feed_eof so the loop ends on its own terms after the reply
            reader.feed_eof()
            await asyncio.wait_for(asyncio.ensure_future(client._read_loop()), 5)
            return await fut

        # The reply resolves, and a *successful* read never terminates the
        # client -- it only stops on EOF, which is the test's own doing.
        self.assertIsNotNone(asyncio.run(main()))

    def test_an_unrecoverable_read_error_still_reports_gone(self):
        """Whatever else goes wrong, the registry slot must be released and
        pending callers resolved to None rather than left hanging."""
        client = self._client_with_reader()

        async def main():
            reader = self._wire(client)
            fut = asyncio.get_event_loop().create_future()
            client._pending.append(fut)
            reader.feed_data(b'%begin 1 1 1\n')
            reader.feed_eof()
            await asyncio.wait_for(asyncio.ensure_future(client._read_loop()), 5)
            return await fut

        self.assertIsNone(asyncio.run(main()))
        self.assertFalse(client.alive)


# ---------------------------------------------------------------------------
# Rate limiting happens before a task is created
# ---------------------------------------------------------------------------

    def test_start_asks_for_the_raised_limit(self):
        """The limit is fixed when the StreamReader is built, so it has to be
        passed to create_subprocess_exec -- patching it afterwards (or not at
        all) leaves the 64 KiB default in place."""
        async def main():
            client = bm._ControlClient('$3')
            captured = {}

            class FakeStdin:
                def write(self, b):
                    pass

                async def drain(self):
                    pass

            async def fake_exec(*args, **kwargs):
                captured.update(kwargs)
                reader = asyncio.StreamReader(limit=kwargs.get('limit', 65536))
                reader.feed_data(b'%begin 1 1 1\n%end 1 1 1\n')
                return SimpleNamespace(stdout=reader, stdin=FakeStdin(),
                                       returncode=None,
                                       terminate=lambda: None)

            with patch.object(bm.asyncio, 'create_subprocess_exec',
                              new=fake_exec):
                await client.start()
            return captured

        captured = asyncio.run(main())
        self.assertEqual(captured.get('limit'), bm._CM_STREAM_LIMIT)
        self.assertGreater(bm._CM_STREAM_LIMIT, 64 * 1024)


class TestRateLimitBeforeTask(unittest.TestCase):
    """on_message must refuse an over-rate or oversized frame without
    creating a task for it.

    asyncio.ensure_future(_handle(raw)) ran for every frame and the rate
    check lived inside _handle, so the coroutine was already created -- and
    could reach a tmux call -- before the limit rejected it.
    """

    def _conn(self, sent):
        conn = bm.WsHandler.__new__(bm.WsHandler)
        conn._token = 'tok'
        conn._authenticated = True
        conn._rate_window_start = time.monotonic()
        conn._rate_count = 0
        conn._pending_tasks = set()
        conn._send = lambda obj: sent.append(obj)
        return conn

    def _drive(self, conn, frames):
        """Call on_message for each frame, with _handle stubbed out, and
        report how many coroutines were actually scheduled."""
        created = []

        async def fake_handle(self, raw):
            return None

        real_ensure = asyncio.ensure_future

        def counting_ensure(coro, *a, **kw):
            created.append(coro)
            return real_ensure(coro, *a, **kw)

        async def main():
            with patch.object(bm.WsHandler, '_handle', new=fake_handle), \
                 patch.object(bm, '_valid_session_token', return_value=True), \
                 patch.object(bm.asyncio, 'ensure_future',
                              side_effect=counting_ensure):
                for raw in frames:
                    conn.on_message(raw)
                await asyncio.sleep(0)   # let handlers run and drain
        asyncio.run(main())
        return created

    def test_over_rate_frame_creates_no_task(self):
        sent = []
        conn = self._conn(sent)
        frames = [json.dumps({'type': 'ping'})] * (bm._WS_RATE_LIMIT + 1)
        created = self._drive(conn, frames)
        # Exactly the allowed number of frames got a task; the one over the
        # limit was refused before scheduling.
        self.assertEqual(len(created), bm._WS_RATE_LIMIT)
        self.assertTrue(any('rate' in m.get('message', '').lower()
                            for m in sent))

    def test_oversized_frame_creates_no_task(self):
        sent = []
        conn = self._conn(sent)
        created = self._drive(conn, ['x' * 20_000])
        self.assertEqual(created, [])
        self.assertTrue(any('large' in m.get('message', '').lower()
                            for m in sent))

    def test_a_frame_under_the_limit_is_scheduled(self):
        sent = []
        conn = self._conn(sent)
        created = self._drive(conn, [json.dumps({'type': 'ping'})])
        self.assertEqual(len(created), 1)
        self.assertEqual(sent, [])


# ---------------------------------------------------------------------------
# Session and backoff tables don't grow without bound
# ---------------------------------------------------------------------------

class TestSessionTablePruning(unittest.TestCase):
    def setUp(self):
        _clear_sessions()

    def tearDown(self):
        _clear_sessions()

    def test_expired_sessions_are_dropped_at_runtime(self):
        old = time.time() - (bm._TOKEN_EXPIRY_DAYS + 1) * 86400
        bm._sessions['stale'] = {'ip': '1.2.3.4', 'paired_at': old,
                                 'last_used': old, 'label': 'x'}
        bm._sessions['fresh'] = {'ip': '1.2.3.4', 'paired_at': time.time(),
                                 'last_used': time.time(), 'label': 'y'}
        bm._prune_sessions()
        self.assertNotIn('stale', bm._sessions)
        self.assertIn('fresh', bm._sessions)

    def test_prune_is_a_noop_when_everything_is_live(self):
        bm._sessions['a'] = {'ip': '', 'paired_at': time.time(),
                             'last_used': time.time()}
        bm._prune_sessions()
        self.assertEqual(len(bm._sessions), 1)

    def test_a_hot_validation_path_sweeps_periodically(self):
        """_valid_session_token runs on every message; the sweep it triggers
        must be rate-limited rather than run each time."""
        bm._sessions['live'] = {'ip': '', 'paired_at': time.time(),
                                'last_used': time.time()}
        bm._token_pruned_at = 0.0
        with patch.object(bm, '_prune_sessions') as prune:
            bm._valid_session_token('live')      # first: sweeps
            bm._valid_session_token('live')      # throttled
            bm._valid_session_token('live')      # throttled
        self.assertEqual(prune.call_count, 1)
        # Once the window has passed it sweeps again.
        bm._token_pruned_at = time.monotonic() - bm._TOKEN_PRUNE_EVERY - 1
        with patch.object(bm, '_prune_sessions') as prune:
            bm._valid_session_token('live')
        prune.assert_called_once()

    def test_valid_token_rejects_an_expired_one(self):
        old = time.time() - (bm._TOKEN_EXPIRY_DAYS + 1) * 86400
        bm._sessions['stale'] = {'ip': '', 'paired_at': old, 'last_used': old}
        self.assertFalse(bm._valid_session_token('stale'))


class TestMonitorBackoffPruning(unittest.TestCase):
    def test_stale_backoff_entries_are_dropped(self):
        mon = bm._TmuxMonitor()
        mon._backoff_until['$1'] = time.monotonic() - 60
        mon._backoff_until['$2'] = time.monotonic() + 60
        mon._prune_backoff()
        self.assertNotIn('$1', mon._backoff_until)
        self.assertIn('$2', mon._backoff_until)

    def test_a_client_dying_sweeps_expired_entries(self):
        """The only writer of _backoff_until is client_gone; it has to sweep
        too, or the dict only ever grows."""
        mon = bm._TmuxMonitor()
        stale = bm._ControlClient('$1')
        mon._clients['$1'] = stale
        mon._backoff_until['$0'] = time.monotonic() - 60   # long expired
        mon.client_gone(stale)
        self.assertNotIn('$0', mon._backoff_until)
        # ...while the entry it just armed for $1 stays.
        self.assertIn('$1', mon._backoff_until)




# ---------------------------------------------------------------------------
# The /proc walk behind pane names is cached across polls
# ---------------------------------------------------------------------------

class TestPaneNameCache(unittest.TestCase):
    """_smarter_pane_name walks /proc for every pane; the topology poll did
    that on every tick. A short TTL cache makes a steady-state poll nearly
    free while still picking up a program change within a tick or two."""

    def setUp(self):
        bm._pane_name_cache_clear()

    def tearDown(self):
        bm._pane_name_cache_clear()

    def test_a_second_call_does_not_walk_proc(self):
        with patch.object(bm, '_smarter_pane_name', return_value='vim') as walk:
            first = bm._smarter_pane_name_cached('1234', 'bash')
            second = bm._smarter_pane_name_cached('1234', 'bash')
        self.assertEqual(first, 'vim')
        self.assertEqual(second, 'vim')
        walk.assert_called_once()

    def test_an_expired_entry_is_recomputed(self):
        with patch.object(bm, '_smarter_pane_name',
                          side_effect=['vim', 'emacs']) as walk:
            bm._smarter_pane_name_cached('1234', 'bash')
            # Force the entry past its TTL.
            _expiry, name = bm._pane_name_cache[1234]
            bm._pane_name_cache[1234] = (time.monotonic() - 1, name)
            got = bm._smarter_pane_name_cached('1234', 'bash')
        self.assertEqual(got, 'emacs')
        self.assertEqual(walk.call_count, 2)

    def test_a_different_pid_is_a_different_entry(self):
        with patch.object(bm, '_smarter_pane_name',
                          side_effect=['vim', 'htop']) as walk:
            a = bm._smarter_pane_name_cached('11', 'bash')
            b = bm._smarter_pane_name_cached('22', 'bash')
        self.assertEqual((a, b), ('vim', 'htop'))
        self.assertEqual(walk.call_count, 2)

    def test_a_non_numeric_pid_falls_back_without_caching(self):
        self.assertEqual(bm._smarter_pane_name_cached('', 'bash'), 'bash')
        self.assertEqual(bm._smarter_pane_name_cached('nope', 'sh'), 'sh')
        self.assertEqual(bm._pane_name_cache, {})

    def test_the_cache_stays_bounded(self):
        # 600 distinct live pids, all fresh, must not grow the cache without
        # limit.
        with patch.object(bm, '_smarter_pane_name', return_value='x'):
            for pid in range(600):
                bm._smarter_pane_name_cached(str(pid), 'bash')
        self.assertLessEqual(len(bm._pane_name_cache), 512)

    def test_a_warm_poll_costs_no_proc_reads(self):
        out = (bm._FIELD_SEP.join([
            '%0', '0', '1', 'bash', '424242', '0', '1',
            '$0', 's', '0', '@0', '0', 'w', '1', '0', '0', '0', '0',
            '', '', '', '', '',
        ]) + '\n')
        with patch.object(bm, '_tmux', return_value=out), \
             patch.object(bm, '_smarter_pane_name', return_value='claude') as walk:
            bm.tmux_list_sessions()
            bm.tmux_list_sessions()
        self.assertEqual(walk.call_count, 1)


if __name__ == '__main__':
    unittest.main(verbosity=2)

