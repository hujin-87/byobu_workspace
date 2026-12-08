#!/usr/bin/python3

import importlib.machinery
import importlib.util
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch


HELPER = Path(__file__).resolve().parents[3] / "lib/byobu/include/byobu-commit-command"
loader = importlib.machinery.SourceFileLoader("byobu_commit_command", str(HELPER))
spec = importlib.util.spec_from_loader(loader.name, loader)
commit = importlib.util.module_from_spec(spec)
loader.exec_module(commit)

MANIFEST = '''<manifest>
  <remote name="vendor" fetch="ssh://git.example.com:29418/platform"
          review="ssh://gerrit.example.com:29418/vendor" revision="remote-branch"/>
  <default remote="vendor" revision="default-branch"/>
  <project name="qc/vendor/camera-kernel" path="vendor/camera-kernel"
           revision="0123456789abcdef0123456789abcdef01234567"/>
  <project name="qc/vendor/camera-kernel-next" path="other/camera-kernel-next"
           upstream="upstream-branch"/>
  <project name="qc/vendor/camx" dest-branch="release-branch"/>
  <project name="qc/vendor/camx-api" revision="feature-branch"/>
</manifest>'''


class CommitCommandTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve()
        (self.root / "init/commit/nested").mkdir(parents=True)
        self.xml = self.root / "init/commit/nested/manifest.xml"
        self.xml.write_text(MANIFEST)
        (self.root / "init/init.txt").write_text(
            "# command\ngit push ssh://gerrit.zyql.com:29418/xxx1 HEAD:refs/for/xxx2\n")

    def tearDown(self):
        self.tmp.cleanup()

    def test_recursive_xml_scan(self):
        self.assertEqual(commit.manifests(self.root / "init"), [self.xml])

    def test_search_and_default_template(self):
        projects, remotes, remote, revision = commit.load_manifest(self.xml)
        self.assertEqual([project["name"] for project in commit.search_projects(projects, "camx")],
                         ["qc/vendor/camx", "qc/vendor/camx-api"])
        command = commit.commit_command(projects[0], remotes, remote, revision,
                                        commit.DEFAULT_TEMPLATE)
        self.assertEqual(command, "git push ssh://gerrit.example.com:29418/"
                                  "qc/vendor/camera-kernel HEAD:refs/for/remote-branch")

    def test_branch_priority(self):
        projects, remotes, remote, revision = commit.load_manifest(self.xml)
        branches = [commit.branch_for(project, remotes, remote, revision)
                    for project in projects]
        self.assertEqual(branches, ["remote-branch", "upstream-branch",
                                    "release-branch", "feature-branch"])

    def test_template_placeholders(self):
        projects, remotes, remote, revision = commit.load_manifest(self.xml)
        command = commit.commit_command(
            projects[0], remotes, remote, revision,
            "git push {pushbase}{project} {short} {path} {branch} {unknown}")
        self.assertEqual(command, "git push ssh://gerrit.example.com:29418/qc/vendor/"
                                  "camera-kernel camera-kernel vendor/camera-kernel "
                                  "remote-branch {unknown}")

    def test_path_match_wins_over_name_search(self):
        projects, _, _, _ = commit.load_manifest(self.xml)
        current = self.root / "vendor/camera-kernel"
        self.assertEqual(commit.find_projects(self.root, current, projects), [projects[0]])

    def test_searches_parents_until_repository_root(self):
        projects, _, _, _ = commit.load_manifest(self.xml)
        current = self.root / "vendor/camera-kernel/drivers/sensor"
        self.assertEqual(commit.matching_commands(self.root, current)[0], [
            "git push ssh://gerrit.zyql.com:29418/qc/vendor/camera-kernel "
            "HEAD:refs/for/remote-branch",
        ])

    def test_reported_nested_adsp_repository(self):
        self.xml.write_text(MANIFEST.replace(
            "</manifest>",
            '<project name="qc/amss/LPAIDSP.HT.1.2" path="amss/LPAIDSP.HT.1.2" '
            'dest-branch="do_sm8845_0710"/></manifest>'))
        current = self.root / "amss/LPAIDSP.HT.1.2/adsp_proc/ssc_drivers"
        self.assertEqual(commit.matching_commands(self.root, current)[0], [
            "git push ssh://gerrit.zyql.com:29418/qc/amss/LPAIDSP.HT.1.2 "
            "HEAD:refs/for/do_sm8845_0710",
        ])

    def test_current_directory_match_wins_over_parent_in_other_manifest(self):
        (self.root / "init/commit/first.xml").write_text(MANIFEST)
        (self.root / "init/commit/second.xml").write_text(MANIFEST.replace(
            "</manifest>",
            '<project name="qc/vendor/child" path="vendor/child" '
            'dest-branch="child-branch"/></manifest>'))
        commands, errors = commit.matching_commands(self.root, self.root / "vendor/child")
        self.assertEqual(errors, [])
        self.assertEqual(commands, [
            "git push ssh://gerrit.zyql.com:29418/qc/vendor/child HEAD:refs/for/child-branch",
        ])

    def test_search_stops_at_window_zero_root(self):
        current = self.root / "vendor/camera-kernel/drivers"
        self.assertEqual(list(commit.search_directories(self.root, current)),
                         [current, current.parent, current.parent.parent, self.root])
        commands, _ = commit.matching_commands(self.root, self.root / "unmatched/child")
        self.assertEqual(commands, [])

    def test_search_outside_root_checks_only_current_directory(self):
        current = Path("/elsewhere/camx")
        self.assertEqual(list(commit.search_directories(self.root, current)), [current])

    def test_name_fallback_and_deduplication(self):
        (self.root / "init/commit/copy.xml").write_text(MANIFEST)
        commands, errors = commit.matching_commands(self.root, self.root / "camx")
        self.assertEqual(errors, [])
        self.assertEqual(commands, [
            "git push ssh://gerrit.zyql.com:29418/qc/vendor/camx HEAD:refs/for/release-branch",
            "git push ssh://gerrit.zyql.com:29418/qc/vendor/camx-api HEAD:refs/for/feature-branch",
        ])

    def test_malformed_xml_does_not_hide_valid_match(self):
        (self.root / "init/commit/bad.xml").write_text("<manifest>")
        commands, errors = commit.matching_commands(self.root, self.root / "vendor/camera-kernel")
        self.assertEqual(len(commands), 1)
        self.assertEqual(len(errors), 1)
        self.assertIn("bad.xml", errors[0])

    def test_locations_use_window_zero_as_root(self):
        results = [subprocess.CompletedProcess([], 0, b"$0\n", b""),
                   subprocess.CompletedProcess([], 0, b"/work/repo\n", b""),
                   subprocess.CompletedProcess([], 0, b"/work/root\n", b"")]
        with patch.dict(os.environ, {"TMUX_PANE": "%1"}), \
                patch.object(commit, "tmux", side_effect=results) as tmux:
            self.assertEqual(commit.locations(),
                             (Path("/work/repo"), Path("/work/root")))
        self.assertEqual(tmux.call_args_list[0].args, ("display-message", "-p", "#{session_id}"))
        self.assertEqual(tmux.call_args_list[1].args,
                         ("display-message", "-p", "-t", "%1", "#{pane_current_path}"))
        self.assertEqual(tmux.call_args_list[2].args,
                         ("display-message", "-p", "-t", "$0:0", "#{pane_current_path}"))

    def test_copy_prefers_wayland_clipboard(self):
        result = subprocess.CompletedProcess([], 0)
        with patch.dict(os.environ, {"DISPLAY": ":1", "WAYLAND_DISPLAY": "wayland-0"}), \
                patch.object(commit.shutil, "which", return_value="/usr/bin/wl-copy"), \
                patch.object(commit.subprocess, "run", return_value=result) as run, \
                patch.object(commit, "tmux"):
            self.assertTrue(commit.copy_to_clipboard("command"))
        self.assertEqual(run.call_args.args[0], ["wl-copy"])
        self.assertEqual(run.call_args.kwargs["input"], b"command")

    def test_copy_falls_back_to_tkinter_owner(self):
        owner = subprocess.CompletedProcess([], 0)
        owner.stdin = Mock()
        with patch.dict(os.environ, {"DISPLAY": ":1"}, clear=True), \
                patch.object(commit.shutil, "which", return_value=None), \
                patch.object(commit.subprocess, "Popen", return_value=owner) as popen, \
                patch.object(commit, "tmux"):
            self.assertTrue(commit.copy_to_clipboard("命令"))
        self.assertEqual(popen.call_args.args[0][-1], "--clipboard-owner")
        owner.stdin.write.assert_called_once_with("命令".encode())

    def test_copy_keeps_tmux_buffer_without_desktop_clipboard(self):
        with patch.dict(os.environ, {}, clear=True), \
                patch.object(commit, "tmux") as tmux:
            self.assertFalse(commit.copy_to_clipboard("command"))
        self.assertEqual(tmux.call_args.args, ("set-buffer", "--", "command"))

    def test_main_prints_displays_and_copies_commands(self):
        command = "git push ssh://gerrit.example.com:29418/repo HEAD:refs/for/main"
        with patch.object(commit, "locations", return_value=(self.root, self.root)), \
                patch.object(commit, "matching_commands", return_value=([command], [])), \
                patch.object(commit, "copy_to_clipboard", return_value=True) as copy, \
                patch.object(commit, "tmux") as tmux, patch("builtins.print") as output:
            self.assertEqual(commit.main(), 0)
        output.assert_called_once_with(command)
        copy.assert_called_once_with(command)
        self.assertEqual(tmux.call_args_list[0].args,
                         ("display-message", "-d", "15000", command))

    def test_main_reports_missing_repository(self):
        with patch.object(commit, "locations", return_value=(self.root, self.root)), \
                patch.object(commit, "matching_commands", return_value=([], [])), \
                patch.object(commit, "tmux") as tmux, patch("sys.stderr"):
            self.assertEqual(commit.main(), 1)
        self.assertEqual(tmux.call_args.args[0], "display-message")
        self.assertIn("未找到仓库递交命令", tmux.call_args.args[-1])


@unittest.skipUnless(shutil.which("tmux"), "tmux not installed")
class TmuxIntegrationTests(unittest.TestCase):
    def test_root_window_and_commit_command_binding(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            repo = root / "vendor/camera-kernel/drivers/sensor"
            repo.mkdir(parents=True)
            (root / "init").mkdir()
            (root / "init/init.txt").write_text(
                "git push ssh://gerrit.zyql.com:29418/xxx1 HEAD:refs/for/xxx2\n")
            (root / "init/manifest.xml").write_text(MANIFEST)
            sock = root / "tmux.sock"
            base = ["tmux", "-S", str(sock), "-f", "/dev/null"]

            def tmux(*args, check=True):
                return subprocess.run(base + list(args), check=check, capture_output=True)

            try:
                tmux("new-session", "-d", "-s", "t", "-c", str(root), "-n", "origin")
                tmux("new-window", "-d", "-t", "t:1", "-c", str(repo), "-n", "repo")
                pane = tmux("display-message", "-p", "-t", "t:1", "#{pane_id}").stdout.decode().strip()
                env = dict(os.environ, TMUX=f"{sock},0,0", TMUX_PANE=pane,
                           DISPLAY="", WAYLAND_DISPLAY="")
                result = subprocess.run([str(HELPER)], env=env, capture_output=True)
                self.assertEqual(result.returncode, 0, result.stderr.decode())
                self.assertEqual(result.stdout.decode().strip(),
                                 "git push ssh://gerrit.zyql.com:29418/qc/vendor/camera-kernel "
                                 "HEAD:refs/for/remote-branch")
                self.assertEqual(tmux("show-buffer").stdout, result.stdout.rstrip(b"\n"))

                source_root = HELPER.parents[3]
                tmux("set-environment", "-g", "BYOBU_PREFIX", str(source_root))
                sourced = subprocess.run(
                    base + ["source-file", str(source_root / "share/byobu/keybindings/f-keys.tmux")],
                    capture_output=True)
                self.assertEqual(sourced.returncode, 0, sourced.stderr.decode())
                binding = tmux("list-keys", "-T", "root", "C-F12").stdout.decode()
                self.assertIn("byobu-commit-command", binding)
            finally:
                subprocess.run(base + ["kill-server"], capture_output=True)


if __name__ == "__main__":
    unittest.main()
