#!/usr/bin/python3

import fcntl
import importlib.machinery
import importlib.util
import os
from pathlib import Path
import pty
import select
import shutil
import struct
import subprocess
import tempfile
import termios
import time
import unittest
from unittest.mock import patch


HELPER = Path(__file__).resolve().parents[3] / "lib/byobu/include/byobu-code-workspace"
loader = importlib.machinery.SourceFileLoader("byobu_code_workspace", str(HELPER))
spec = importlib.util.spec_from_loader(loader.name, loader)
workspace = importlib.util.module_from_spec(spec)
loader.exec_module(workspace)


class JsoncTests(unittest.TestCase):
    def test_comments_and_trailing_commas_preserve_strings(self):
        text = '''{
            // comment
            "url": "https://example.com/*literal*/",
            "folders": [{"path": "one//two",},],
        }'''
        self.assertEqual(workspace.strip_jsonc(text).split('"url": ')[1].split(",")[0],
                         '"https://example.com/*literal*/"')
        import json
        self.assertEqual(json.loads(workspace.strip_jsonc(text))["folders"],
                         [{"path": "one//two"}])

    def test_escaped_quotes(self):
        import json
        text = '{"folders": [/* hi */ {"path": "a\\\"//b",},],}'
        self.assertEqual(json.loads(workspace.strip_jsonc(text))["folders"],
                         [{"path": 'a"//b'}])

    def test_relative_paths_and_order(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "z").mkdir()
            file = root / "test.code-workspace"
            file.write_text('{"folders": [{"path": "z/"}, {"path": "."},]}')
            self.assertEqual(workspace.workspace_folders(file),
                             [(root / "z").resolve(), root.resolve()])

    def test_multiple_workspaces_sorted(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in ("z.code-workspace", "a.code-workspace", "other.txt"):
                (root / name).touch()
            self.assertEqual([p.name for p in workspace.find_workspaces(root)],
                             ["a.code-workspace", "z.code-workspace"])


class TmuxTests(unittest.TestCase):
    def test_reuses_active_matching_pane(self):
        root = Path("/tmp/project")
        panes = [(root, "%1", "@1", False), (root, "%2", "@2", True)]
        with patch.object(workspace, "tmux") as tmux:
            self.assertEqual(workspace.apply_folder(root, panes), ("reused", "@2"))
        self.assertEqual(tmux.call_args_list[0].args,
                         ("rename-window", "-t", "@2", "--", "project"))
        self.assertEqual(tmux.call_args_list[1].args, ("select-window", "-t", "@2"))
        self.assertEqual(tmux.call_args_list[2].args, ("select-pane", "-t", "%2"))
        self.assertEqual(tmux.call_count, 3)

    def test_creates_missing_folder(self):
        root = Path("/tmp/project")
        with patch.object(workspace, "tmux") as tmux:
            tmux.return_value.stdout = b"@7\n"
            self.assertEqual(workspace.apply_folder(root, []), ("opened", "@7"))
        self.assertEqual(tmux.call_args_list[0].args,
                         ("new-window", "-d", "-P", "-F", "#{window_id}",
                          "-c", str(root), "-n", "project"))
        self.assertEqual(tmux.call_args_list[1].args, ("select-window", "-t", "@7"))

    def test_open_workspaces_reuses_and_deduplicates(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            first = root / "first"
            second = root / "second"
            first.mkdir()
            second.mkdir()
            (root / "test.code-workspace").write_text(
                '{"folders": [{"path": "first"}, {"path": "second"},'
                ' {"path": "first/"}]}')
            panes = [(first, "%1", "@1", True)]
            with patch.object(workspace, "current_location", return_value=("@0", root)), \
                    patch.object(workspace, "session_panes", return_value=panes), \
                    patch.object(workspace, "tmux") as tmux:
                tmux.return_value.stdout = b"@2\n"
                self.assertEqual(workspace.open_workspaces(root), 0)
            commands = [call.args for call in tmux.call_args_list]
            self.assertFalse(any(command[0] == "new-window" and command[-3] == str(first)
                                 for command in commands))
            self.assertTrue(any(command[0] == "new-window" and command[-3] == str(second)
                                for command in commands))
            self.assertEqual(sum(command[0] == "new-window" for command in commands), 1)

    def test_bad_workspace_does_not_block_good_one(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "folder").mkdir()
            (root / "a.code-workspace").write_text("not json")
            (root / "b.code-workspace").write_text('{"folders": [{"path": "folder"}]}')
            with patch.object(workspace, "current_location", return_value=("@0", root)), \
                    patch.object(workspace, "session_panes", return_value=[]), \
                    patch.object(workspace, "tmux") as tmux, \
                    patch("sys.stderr"):
                tmux.return_value.stdout = b"@1\n"
                self.assertEqual(workspace.open_workspaces(root), 1)
            self.assertEqual(sum(call.args[0] == "new-window"
                                 for call in tmux.call_args_list), 1)

    def test_dry_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "folder").mkdir()
            (root / "test.code-workspace").write_text('{"folders": [{"path": "folder"}]}')
            with patch("builtins.print") as output:
                self.assertEqual(workspace.open_workspaces(root, dry_run=True), 0)
            self.assertEqual(output.call_args.args[0],
                             f"opened\t{root / 'folder'}\tfolder\t-")


@unittest.skipUnless(os.environ.get("BYOBU_TEST_TMUX") == "1"
                     and shutil.which("tmux"), "set BYOBU_TEST_TMUX=1")
class TmuxIntegrationTests(unittest.TestCase):
    def test_creates_then_reuses_windows(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            first = root / "first"
            second = root / "second"
            first.mkdir()
            second.mkdir()
            (root / "test.code-workspace").write_text(
                '{"folders": [{"path": "first"}, {"path": "second"}]}')
            sock = root / "tmux.sock"
            base = ["tmux", "-S", str(sock), "-f", "/dev/null"]

            def tmux(*args):
                return subprocess.run(base + list(args), check=True,
                                      stdout=subprocess.PIPE, stderr=subprocess.PIPE)

            try:
                tmux("new-session", "-d", "-s", "t", "-c", str(root), "-n", "origin")
                source_root = HELPER.parents[3]
                tmux("set-environment", "-g", "BYOBU_PREFIX", str(source_root))
                sourced = subprocess.run(
                    base + ["source-file", str(source_root / "share/byobu/keybindings/f-keys.tmux")],
                    capture_output=True)
                self.assertEqual(sourced.returncode, 0, sourced.stderr.decode())
                binding = tmux("list-keys", "-T", "root", "F12").stdout.decode()
                self.assertIn("byobu-code-workspace", binding)
                self.assertEqual(tmux("show-options", "-gv", "prefix").stdout.decode().strip(), "C-a")
                pane = tmux("display-message", "-p", "#{pane_id}").stdout.decode().strip()
                env = dict(os.environ, TMUX=f"{sock},0,0", TMUX_PANE=pane)
                command = [str(HELPER), "--directory", str(root)]
                client, master = pty.fork()
                if client == 0:
                    os.execvpe("tmux", base + ["attach-session", "-t", "t"],
                               dict(env, TERM="xterm"))
                try:
                    for _ in range(50):
                        attached = tmux("list-clients", "-F", "#{client_session}").stdout
                        if b"t\n" in attached:
                            break
                        time.sleep(0.1)
                    os.write(master, b"\x1b[24~")
                    for _ in range(50):
                        if len(tmux("list-windows", "-t", "t", "-F", "#W").stdout.splitlines()) == 3:
                            break
                        time.sleep(0.1)
                finally:
                    os.close(master)
                    os.waitpid(client, 0)
                windows = tmux("list-windows", "-t", "t", "-F", "#W").stdout.decode().splitlines()
                self.assertEqual(sorted(windows), ["first", "origin", "second"])
                first_window = tmux("display-message", "-p", "-t", f"t:{windows.index('first')}",
                                    "#{window_id} #{pane_current_path}").stdout.decode().strip()
                result = subprocess.run(command, env=env, capture_output=True)
                self.assertEqual(result.returncode, 0, result.stderr.decode())
                self.assertEqual(tmux("list-windows", "-t", "t").stdout.count(b"\n"), 3)
                self.assertEqual(tmux("display-message", "-p", "-t", f"t:{windows.index('first')}",
                                      "#{window_id} #{pane_current_path}").stdout.decode().strip(),
                                 first_window)
            finally:
                subprocess.run(base + ["kill-server"], capture_output=True)

    def test_ctrl_k_kills_current_window(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sock = root / "tmux.sock"
            base = ["tmux", "-S", str(sock), "-f", "/dev/null"]

            def tmux(*args):
                return subprocess.run(base + list(args), check=True,
                                      stdout=subprocess.PIPE, stderr=subprocess.PIPE)

            try:
                tmux("new-session", "-d", "-s", "t", "-c", str(root), "-n", "origin")
                tmux("new-window", "-d", "-t", "t:1", "-c", str(root), "-n", "current")
                tmux("select-window", "-t", "t:1")
                source_root = HELPER.parents[3]
                tmux("set-environment", "-g", "BYOBU_PREFIX", str(source_root))
                sourced = subprocess.run(
                    base + ["source-file", str(source_root / "share/byobu/keybindings/f-keys.tmux")],
                    capture_output=True)
                self.assertEqual(sourced.returncode, 0, sourced.stderr.decode())
                pane = tmux("display-message", "-p", "-t", "t:1", "#{pane_id}").stdout.decode().strip()
                env = dict(os.environ, TMUX=f"{sock},0,0", TMUX_PANE=pane)
                client, master = pty.fork()
                if client == 0:
                    os.execvpe("tmux", base + ["attach-session", "-t", "t"],
                               dict(env, TERM="xterm"))
                try:
                    for _ in range(50):
                        if b"t\n" in tmux("list-clients", "-F", "#{client_session}").stdout:
                            break
                        time.sleep(0.1)
                    os.write(master, b"\x0b")
                    for _ in range(50):
                        windows = tmux("list-windows", "-t", "t", "-F", "#W").stdout.splitlines()
                        if windows == [b"origin"]:
                            break
                        time.sleep(0.1)
                    self.assertEqual(windows, [b"origin"])
                    binding = tmux("list-keys", "-T", "root", "C-k").stdout.decode()
                    self.assertIn("kill-window", binding)
                finally:
                    os.close(master)
                    os.waitpid(client, 0)
            finally:
                subprocess.run(base + ["kill-server"], capture_output=True)

    def test_ctrl_t_opens_and_closes_shortcut_help_popup(self):
        commands = subprocess.run(["tmux", "list-commands"], capture_output=True)
        if b"display-menu" not in commands.stdout:
            self.skipTest("tmux display-menu not supported")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sock = root / "tmux.sock"
            base = ["tmux", "-S", str(sock), "-f", "/dev/null"]

            def tmux(*args):
                return subprocess.run(base + list(args), check=True,
                                      stdout=subprocess.PIPE, stderr=subprocess.PIPE)

            try:
                tmux("new-session", "-d", "-s", "t", "-c", str(root), "-n", "origin")
                source_root = HELPER.parents[3]
                tmux("set-environment", "-g", "BYOBU_PREFIX", str(source_root))
                sourced = subprocess.run(
                    base + ["source-file", str(source_root / "share/byobu/keybindings/f-keys.tmux")],
                    capture_output=True)
                self.assertEqual(sourced.returncode, 0, sourced.stderr.decode())
                pane = tmux("display-message", "-p", "#{pane_id}").stdout.decode().strip()
                env = dict(os.environ, TMUX=f"{sock},0,0", TMUX_PANE=pane)
                client, master = pty.fork()
                if client == 0:
                    fcntl.ioctl(0, termios.TIOCSWINSZ,
                                struct.pack("HHHH", 40, 120, 0, 0))
                    os.execvpe("tmux", base + ["attach-session", "-t", "t"],
                               dict(env, TERM="xterm"))
                try:
                    for _ in range(50):
                        if b"t\n" in tmux("list-clients", "-F", "#{client_session}").stdout:
                            break
                        time.sleep(0.1)
                    os.write(master, b"\x14")
                    output = b""
                    for _ in range(50):
                        if select.select([master], [], [], 0.1)[0]:
                            output += os.read(master, 65536)
                        if all(name.encode() in output
                               for name in ("F12", "Ctrl+F12", "Ctrl+K", "Ctrl+T")):
                            break
                    self.assertIn("Byobu 快捷键".encode(), output)
                    for shortcut in ("F12", "Ctrl+F12", "Ctrl+K", "Ctrl+T"):
                        self.assertIn(shortcut.encode(), output)
                    os.write(master, b"q")
                    output = b""
                    for _ in range(50):
                        if select.select([master], [], [], 0.1)[0]:
                            output += os.read(master, 65536)
                        if output:
                            break
                    self.assertNotIn("按 q / Esc 关闭".encode(), output)
                    binding = tmux("list-keys", "-T", "root", "C-t").stdout.decode()
                    self.assertIn("byobu-shortcut-help", binding)
                finally:
                    os.close(master)
                    os.waitpid(client, 0)
            finally:
                subprocess.run(base + ["kill-server"], capture_output=True)


if __name__ == "__main__":
    unittest.main()
