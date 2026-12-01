import tempfile
import unittest
import os
from pathlib import Path
from unittest.mock import patch

from git import Repo

from src.git_operations import GitOperationError, GitOperations
from src.pull_requests import (
    PullRequestRequest,
    parse_remote_repository,
)


class GitOperationsTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.operations = GitOperations(str(self.root))
        self.operations.run("init")
        self.repository = Repo(self.root)
        self.addCleanup(self.repository.close)
        with self.repository.config_writer() as config:
            config.set_value("user", "name", "Explorer Test")
            config.set_value("user", "email", "explorer@example.invalid")
            config.set_value("commit", "gpgsign", "false")

    def write_file(self, name, content="new content\n"):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
        return str(path)

    def test_pull_request_remote_provider_detection(self):
        github = parse_remote_repository("git@github.com:owner/repository.git")
        bitbucket = parse_remote_repository("https://bitbucket.org/team/project.git")
        bitbucket_ssh_alias = parse_remote_repository(
            "git@ssh.bitbucket.org:appareo-aviation/playtu.git"
        )
        unsupported = parse_remote_repository("https://example.com/team/project.git")

        self.assertEqual(github.provider, "github")
        self.assertEqual(github.owner, "owner")
        self.assertEqual(github.repository, "repository")
        self.assertEqual(bitbucket.provider, "bitbucket")
        self.assertEqual(bitbucket.owner, "team")
        self.assertEqual(bitbucket.repository, "project")
        self.assertEqual(bitbucket_ssh_alias.provider, "bitbucket")
        self.assertEqual(bitbucket_ssh_alias.owner, "appareo-aviation")
        self.assertEqual(bitbucket_ssh_alias.repository, "playtu")
        self.assertEqual(
            bitbucket_ssh_alias.web_url,
            "https://bitbucket.org/appareo-aviation/playtu",
        )
        self.assertIsNone(unsupported)

    def test_detects_repository_from_nested_folder(self):
        nested = self.root / "nested"
        nested.mkdir()
        self.assertIn("No commits yet", GitOperations(str(nested)).run("status"))

    def test_icon_status_and_folder_aggregation(self):
        clean = self.write_file("clean/file.txt")
        modified = self.write_file("changed/file.txt")
        deleted = self.write_file("removed/file.txt")
        ignored_rules = self.write_file(".gitignore", "cache/\n*.tmp\n")
        self.operations.run("stage", [clean, modified, deleted, ignored_rules])
        self.operations.run("commit", message="Initial icons")
        Path(modified).write_text("changed\n")
        Path(deleted).unlink()
        added = self.write_file("added/file.txt")
        self.operations.run("stage", [added])
        untracked = self.write_file("new/file\nname.txt")
        ignored = self.write_file("cache/deep/file.txt")
        ignored_file = self.write_file("scratch.tmp")

        snapshot = GitOperations(str(self.root / "clean")).icon_status()

        for path, expected in (
            (clean, "clean"), (modified, "modified"), (deleted, "deleted"),
            (added, "added"), (untracked, "untracked"), (ignored, "ignored"),
            (ignored_file, "ignored"), (self.root / "clean", "clean"),
            (self.root / "changed", "modified"), (self.root / "removed", "deleted"),
            (self.root / "added", "added"), (self.root / "new", "untracked"),
            (self.root, "deleted"), (self.root / ".git/config", None),
            (self.root.parent / "outside", None),
        ):
            with self.subTest(path=path):
                self.assertEqual(snapshot.status_for(str(path)), expected)

    def test_icon_status_ignored_files_do_not_dirty_parent_folders(self):
        tracked = self.write_file("folder/file.txt")
        rules = self.write_file(".gitignore", "cache/\n*.tmp\n")
        self.operations.run("stage", [tracked, rules])
        self.operations.run("commit", message="Clean with ignored files")
        ignored = self.write_file("cache/file.txt")
        self.write_file("folder/scratch.tmp")
        snapshot = self.operations.icon_status()
        self.assertEqual(snapshot.status_for(ignored), "ignored")
        self.assertEqual(snapshot.status_for(str(self.root / "folder")), "clean")
        self.assertEqual(snapshot.status_for(str(self.root)), "clean")
        self.assertIsNone(snapshot.status_for(str(self.root / "absent")))

    def test_icon_status_empty_repository_root_is_clean(self):
        snapshot = self.operations.icon_status()
        self.assertEqual(snapshot.status_for(str(self.root)), "clean")
        self.assertEqual(snapshot.branch, self.repository.active_branch.name)

    def test_icon_status_tracks_branch_switch_and_detached_head(self):
        path = self.write_file("tracked.txt")
        self.operations.run("stage", [path])
        self.operations.run("commit", message="Initial branch indicator")
        self.operations.run("create_branch", ["indicator-branch"])
        self.assertEqual(self.operations.icon_status().branch, "indicator-branch")
        self.repository.git.checkout("--detach", "HEAD")
        self.assertIsNone(self.operations.icon_status().branch)

    def test_icon_status_rename_updates_both_parent_folders(self):
        original = self.write_file("old/file.txt")
        self.operations.run("stage", [original])
        self.operations.run("commit", message="Initial rename")
        destination = self.root / "new/file.txt"
        destination.parent.mkdir()
        Path(original).rename(destination)
        self.operations.run("stage", [str(self.root)])
        snapshot = self.operations.icon_status()
        for path in (destination, destination.parent, Path(original).parent):
            self.assertEqual(snapshot.status_for(str(path)), "modified")

    def test_icon_status_conflicts_override_other_folder_states(self):
        path = self.write_file("folder/file.txt", "base\n")
        self.operations.run("stage", [path])
        self.operations.run("commit", message="Base")
        original_branch = self.repository.active_branch.name
        self.operations.run("create_branch", ["conflict"])
        Path(path).write_text("branch\n")
        self.operations.run("stage", [path])
        self.operations.run("commit", message="Branch")
        self.operations.run("switch", [original_branch])
        Path(path).write_text("main\n")
        self.operations.run("stage", [path])
        self.operations.run("commit", message="Main")
        self.repository.git.merge("conflict", with_exceptions=False)
        snapshot = self.operations.icon_status()
        for entry in (path, str(self.root / "folder"), str(self.root)):
            self.assertEqual(snapshot.status_for(entry), "conflicted")

    def test_clone_local_repository_into_explicit_destination(self):
        source_file = self.write_file("source file.txt", "clone content\n")
        self.operations.run("stage", [source_file])
        self.operations.run("commit", message="Initial clone source")
        destination = self.root / "local clones" / "sample repository"
        destination.parent.mkdir()

        output = GitOperations(str(destination.parent)).run(
            "clone", [str(self.root), str(destination)]
        )

        self.assertIn(str(destination), output)
        self.assertEqual((destination / "source file.txt").read_text(), "clone content\n")
        with Repo(destination) as cloned:
            self.assertEqual(cloned.head.commit.message.strip(), "Initial clone source")

    def test_clone_rejects_empty_url_password_and_nonempty_destination(self):
        destination = self.root / "destination"
        destination.mkdir()
        (destination / "keep.txt").write_text("keep\n")
        for url, target in (
            ("", self.root / "empty-url"),
            ("https://user:token@example.com/repo.git", self.root / "embedded-password"),
            (str(self.root), destination),
        ):
            with self.subTest(url=url), self.assertRaises(GitOperationError):
                self.operations.run("clone", [url, str(target)])
        self.assertEqual((destination / "keep.txt").read_text(), "keep\n")

    def test_branch_list_create_switch_and_track_remote(self):
        path = self.write_file("tracked.txt")
        self.operations.run("stage", [path])
        self.operations.run("commit", message="Initial branch commit")
        main_branch = self.repository.active_branch.name
        self.operations.run("create_branch", ["local-only"])
        self.assertEqual(self.repository.active_branch.name, "local-only")
        self.assertIsNone(self.repository.active_branch.tracking_branch())

        with tempfile.TemporaryDirectory() as directory:
            with Repo.init(Path(directory) / "remote.git", bare=True) as remote:
                self.repository.create_remote("origin", remote.git_dir)
                self.repository.git.push("origin", "local-only:remote-feature")
                self.operations.run("switch", [main_branch])

                info = self.operations.branch_info()
                remote_feature = next(item for item in info.remote if item[1] == "remote-feature")
                self.assertEqual(info.current, main_branch)
                self.assertEqual(set(info.local), {main_branch, "local-only"})
                self.assertNotIn(("origin/HEAD", "HEAD"), info.remote)

                self.operations.run("track", list(remote_feature))
                self.assertEqual(self.repository.active_branch.name, "remote-feature")
                tracking = self.repository.active_branch.tracking_branch()
                self.assertEqual(tracking.name, remote_feature[0])

    def test_tracking_remote_branch_allows_custom_local_name_and_missing_remote_fails(self):
        path = self.write_file("tracked.txt")
        self.operations.run("stage", [path])
        self.operations.run("commit", message="Initial branch commit")
        branch = self.repository.active_branch.name
        with tempfile.TemporaryDirectory() as directory:
            with Repo.init(Path(directory) / "remote.git", bare=True) as remote:
                self.repository.create_remote("origin", remote.git_dir)
                self.repository.git.push("--set-upstream", "origin", branch)
                with self.assertRaisesRegex(GitOperationError, "does not exist"):
                    self.operations.run("track", ["origin/missing", "custom"])
                self.operations.run("track", [f"origin/{branch}", "custom-local"])
                self.assertEqual(self.repository.active_branch.name, "custom-local")
                self.assertEqual(
                    self.repository.active_branch.tracking_branch().name,
                    f"origin/{branch}",
                )

    def test_publish_branch_sets_upstream_and_rejects_unknown_remote(self):
        path = self.write_file("tracked.txt")
        self.operations.run("stage", [path])
        self.operations.run("commit", message="Initial publish commit")
        self.operations.run("create_branch", ["git2"])
        with tempfile.TemporaryDirectory() as directory:
            with Repo.init(Path(directory) / "remote.git", bare=True) as remote:
                self.repository.create_remote("origin", remote.git_dir)
                info = self.operations.branch_info()
                self.assertEqual(info.current, "git2")
                self.assertIsNone(info.upstream)
                self.assertEqual(info.remotes, ["origin"])
                with self.assertRaisesRegex(GitOperationError, "does not exist"):
                    self.operations.run("publish", ["missing", "git2"])

                output = self.operations.run("publish", ["origin", "git2"])

                self.assertIn("set its upstream", output)
                self.assertEqual(self.repository.active_branch.tracking_branch().name, "origin/git2")
                self.assertEqual(remote.commit("git2"), self.repository.head.commit)

    def test_remote_url_is_reported_and_can_be_updated(self):
        with tempfile.TemporaryDirectory() as directory:
            with Repo.init(Path(directory) / "remote.git", bare=True) as remote:
                self.repository.create_remote("origin", remote.git_dir)
                info = self.operations.branch_info()
                self.assertEqual(info.remote_urls["origin"], remote.git_dir)

                output = self.operations.run(
                    "set_remote_url",
                    ["origin", "https://github.com/example/repository.git"],
                )
                self.assertIn("Updated remote 'origin' URL", output)
                self.assertEqual(
                    self.repository.remotes.origin.url,
                    "https://github.com/example/repository.git",
                )

                with self.assertRaisesRegex(GitOperationError, "does not exist"):
                    self.operations.run("set_remote_url", ["missing", "https://example.invalid/repo.git"])
                with self.assertRaisesRegex(GitOperationError, "URL is required"):
                    self.operations.run("set_remote_url", ["origin", ""])

    def test_branch_switch_preserves_changes_and_invalid_branch_names_fail(self):
        path = self.write_file("tracked.txt", "initial\n")
        self.operations.run("stage", [path])
        self.operations.run("commit", message="Initial branch commit")
        current = self.repository.active_branch.name
        self.operations.run("create_branch", ["other"])
        Path(path).write_text("other branch content\n")
        self.operations.run("stage", [path])
        self.operations.run("commit", message="Different branch contents")
        self.operations.run("switch", [current])
        Path(path).write_text("local change\n")
        with self.assertRaises(GitOperationError):
            self.operations.run("switch", ["other"])
        self.assertEqual(self.repository.active_branch.name, current)
        for action, paths in (("create_branch", ["bad..name"]), ("switch", ["missing"])):
            with self.subTest(action=action), self.assertRaises(GitOperationError):
                self.operations.run(action, paths)

    def test_timeout_options_are_platform_aware(self):
        for platform in ("win32", "darwin", "linux"):
            for seconds in (30, 120):
                with self.subTest(platform=platform, seconds=seconds), patch(
                    "src.git_operations.sys.platform", platform
                ):
                    expected = {} if platform == "win32" else {"kill_after_timeout": seconds}
                    self.assertEqual(self.operations._timeout_options(seconds), expected)

    def test_changes_separate_modified_untracked_and_staged_repository_wide(self):
        modified = self.write_file("modified.txt")
        deleted = self.write_file("deleted.txt")
        self.operations.run("stage", [modified, deleted])
        self.operations.run("commit", message="Initial files")
        Path(modified).write_text("staged change\n")
        self.operations.run("stage", [modified])
        Path(modified).write_text("additional working change\n")
        Path(deleted).unlink()
        self.write_file("new\nfile.txt")
        self.write_file(".gitignore", "ignored.txt\n")
        self.write_file("ignored.txt")
        nested = self.root / "nested"
        nested.mkdir()

        changes = GitOperations(str(nested)).run("staging")

        self.assertEqual(Path(changes.root), self.root)
        self.assertEqual({change.path for change in changes.modified}, {"modified.txt", "deleted.txt"})
        self.assertEqual({change.path for change in changes.untracked}, {".gitignore", "new\nfile.txt"})
        self.assertEqual([change.path for change in changes.staged], ["modified.txt"])
        self.assertEqual(changes.branch, self.repository.active_branch.name)

    def test_file_diff_shows_unstaged_changes_for_the_selected_file(self):
        path = self.write_file("folder/file with spaces.txt", "original\n")
        self.operations.run("stage", [path])
        self.operations.run("commit", message="Initial file")
        Path(path).write_text("staged change\n")
        self.operations.run("stage", [path])
        Path(path).write_text("staged change\nunstaged change\n")

        diff = self.operations.run("file_diff", [path])

        self.assertIn("+unstaged change", diff)
        self.assertNotIn("+staged change", diff)
        self.assertIn("No unstaged changes.", self.operations.run("file_diff", [self.write_file("clean.txt")]))

    def test_changes_before_first_commit_and_empty_repository(self):
        self.assertEqual(self.operations.run("staging").staged, [])
        path = self.write_file("new file.txt")
        self.operations.run("stage", [path])
        changes = self.operations.run("unstaging")
        self.assertEqual([change.path for change in changes.staged], ["new file.txt"])
        self.assertEqual(changes.modified, [])
        self.assertEqual(changes.untracked, [])

    def test_staged_rename_includes_both_paths_for_unstaging(self):
        original = self.write_file("old name.txt")
        self.operations.run("stage", [original])
        self.operations.run("commit", message="Initial file")
        renamed = str(self.root / "new name.txt")
        Path(original).rename(renamed)
        self.operations.run("stage", [original, renamed])

        changes = self.operations.run("unstaging")

        self.assertEqual(len(changes.staged), 1)
        self.assertEqual(changes.staged[0].path, "new name.txt")
        self.assertEqual(changes.staged[0].original_path, "old name.txt")
        self.operations.run("unstage", [renamed, original])
        self.assertEqual(self.operations.run("diff"), "No staged changes.")
        self.assertTrue(Path(renamed).exists())

    def test_restore_modes_preserve_other_files_and_handle_staged_additions(self):
        path = self.write_file("[tracked].txt", "committed\n")
        deleted = self.write_file("deleted.txt", "deleted\n")
        self.operations.run("stage", [path, deleted])
        self.operations.run("commit", message="Initial files")
        Path(path).write_text("staged\n")
        self.operations.run("stage", [path])
        Path(path).write_text("unstaged\n")
        Path(deleted).unlink()
        added = self.write_file("added.txt")
        self.operations.run("stage", [added])
        untracked = self.write_file("untracked.txt")

        changes = self.operations.run("restoring")
        self.assertEqual({entry.path for entry in changes.worktree}, {"[tracked].txt", "deleted.txt"})
        self.assertEqual({entry.path for entry in changes.head}, {"[tracked].txt", "deleted.txt", "added.txt"})
        self.operations.run("restore_worktree", [path, deleted])
        self.assertEqual(Path(path).read_text(), "staged\n")
        self.assertEqual(Path(deleted).read_text(), "deleted\n")
        self.assertIn("+staged", self.operations.run("diff"))
        self.operations.run("restore_head", [path, added])
        self.assertEqual(Path(path).read_text(), "committed\n")
        self.assertFalse(Path(added).exists())
        self.assertTrue(Path(untracked).exists())
        self.assertEqual(self.operations.run("diff"), "No staged changes.")

    def test_restore_rename_and_untracked_collision(self):
        original = self.write_file("old.txt", "original\n")
        self.operations.run("stage", [original])
        self.operations.run("commit", message="Initial file")
        renamed = str(self.root / "new.txt")
        Path(original).rename(renamed)
        self.operations.run("stage", [original, renamed])
        changes = self.operations.run("restoring")
        self.assertEqual([(entry.path, entry.original_path) for entry in changes.head], [("new.txt", "old.txt")])
        self.write_file("old.txt", "untracked replacement\n")
        with self.assertRaisesRegex(GitOperationError, "untracked"):
            self.operations.run("restore_head", [renamed, original])
        self.assertEqual(Path(original).read_text(), "untracked replacement\n")
        self.assertTrue(Path(renamed).exists())
        Path(original).unlink()
        self.operations.run("restore_head", [renamed, original])
        self.assertEqual(Path(original).read_text(), "original\n")
        self.assertFalse(Path(renamed).exists())

    def test_restore_before_first_commit_and_invalid_selections(self):
        path = self.write_file("new.txt", "staged\n")
        self.operations.run("stage", [path])
        Path(path).write_text("unstaged\n")
        self.assertFalse(self.operations.run("restoring").has_head)
        with self.assertRaisesRegex(GitOperationError, "no commit"):
            self.operations.run("restore_head", [path])
        self.operations.run("restore_worktree", [path])
        self.assertEqual(Path(path).read_text(), "staged\n")
        for paths in ([], [path], [self.write_file("untracked.txt")], [str(self.root)]):
            with self.subTest(paths=paths), self.assertRaises(GitOperationError):
                self.operations.run("restore_worktree", paths)

    def test_restore_conflict_from_head_only(self):
        path = self.write_file("conflict.txt", "base\n")
        self.operations.run("stage", [path])
        self.operations.run("commit", message="Base")
        branch = self.repository.active_branch.name
        self.operations.run("create_branch", ["other"])
        Path(path).write_text("other\n")
        self.operations.run("stage", [path])
        self.operations.run("commit", message="Other")
        self.operations.run("switch", [branch])
        Path(path).write_text("current\n")
        self.operations.run("stage", [path])
        self.operations.run("commit", message="Current")
        self.repository.git.merge("other", with_exceptions=False)
        changes = self.operations.run("restoring")
        self.assertEqual(changes.worktree, [])
        self.assertEqual([entry.path for entry in changes.head], ["conflict.txt"])
        self.operations.run("restore_head", [path])
        self.assertEqual(Path(path).read_text(), "current\n")
        self.assertFalse(self.repository.index.unmerged_blobs())

    def test_restore_does_not_overwrite_ignored_replacement(self):
        path = self.write_file("tracked.txt")
        self.operations.run("stage", [path])
        self.operations.run("commit", message="Initial file")
        Path(path).unlink()
        self.operations.run("stage", [path])
        rules = self.write_file(".gitignore", "tracked.txt\n")
        self.operations.run("stage", [rules])
        self.write_file("tracked.txt", "ignored replacement\n")
        with self.assertRaisesRegex(GitOperationError, "untracked"):
            self.operations.run("restore_head", [path])
        self.assertEqual(Path(path).read_text(), "ignored replacement\n")

    def test_stage_and_unstage_before_first_commit_preserves_file(self):
        path = self.write_file("new file.txt")
        self.operations.run("stage", [path])
        self.assertIn("new file.txt", self.operations.run("diff"))
        Path(path).write_text("changed after staging\n")
        self.operations.run("unstage", [path])
        self.assertEqual(self.operations.run("diff"), "No staged changes.")
        self.assertEqual(Path(path).read_text(), "changed after staging\n")

    def test_commit_includes_only_staged_changes(self):
        staged = self.write_file("staged.txt")
        self.write_file("untracked.txt")
        self.operations.run("stage", [staged])
        self.operations.run("commit", message="First commit")
        self.assertEqual(self.repository.head.commit.message.strip(), "First commit")
        self.assertEqual(list(self.repository.head.commit.tree), [self.repository.head.commit.tree["staged.txt"]])
        self.assertIn("untracked.txt", self.operations.run("status"))

    def test_unstage_after_commit_preserves_working_changes(self):
        path = self.write_file("tracked.txt")
        self.operations.run("stage", [path])
        self.operations.run("commit", message="First commit")
        Path(path).write_text("modified\n")
        self.operations.run("stage", [path])
        self.operations.run("unstage", [path])
        self.assertEqual(self.operations.run("diff"), "No staged changes.")
        self.assertEqual(Path(path).read_text(), "modified\n")

    def test_filenames_are_literal_not_pathspec_patterns(self):
        literal = self.write_file("[sample].txt")
        self.write_file("s.txt")
        self.operations.run("stage", [literal])
        self.assertEqual(list(self.repository.index.entries), [("[sample].txt", 0)])

    def test_rejects_paths_outside_repository_and_git_metadata(self):
        for path in (str(self.root.parent / "outside.txt"), str(self.root / ".git" / "config")):
            with self.subTest(path=path), self.assertRaises(GitOperationError):
                self.operations.run("stage", [path])

    def test_rejects_empty_selection_and_commit_message(self):
        for action in ("stage", "unstage", "commit"):
            with self.subTest(action=action), self.assertRaises(GitOperationError):
                self.operations.run(action)

    def test_init_refuses_existing_repository_or_nested_repository(self):
        nested = self.root / "nested"
        nested.mkdir()
        with self.assertRaises(GitOperationError):
            GitOperations(str(nested)).run("init")
        self.assertFalse((nested / ".git").exists())

    def test_non_repository_has_actionable_error(self):
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(GitOperationError, "not inside a Git repository"):
                GitOperations(directory).run("status")

    def test_push_and_pull_use_configured_upstream(self):
        path = self.write_file("tracked.txt")
        self.operations.run("stage", [path])
        self.operations.run("commit", message="Initial commit")
        with tempfile.TemporaryDirectory() as directory:
            with Repo.init(Path(directory) / "remote.git", bare=True) as remote:
                self.repository.create_remote("origin", remote.git_dir)
                branch = self.repository.active_branch.name
                self.repository.git.push("--set-upstream", "origin", branch)
                Path(path).write_text("local change\n")
                self.operations.run("stage", [path])
                self.operations.run("commit", message="Local change")

                self.assertTrue(self.operations.run("push"))
                self.assertEqual(remote.commit(branch), self.repository.head.commit)

                with Repo.clone_from(remote.git_dir, Path(directory) / "other", branch=branch) as other:
                    with other.config_writer() as config:
                        config.set_value("user", "name", "Explorer Test")
                        config.set_value("user", "email", "explorer@example.invalid")
                        config.set_value("commit", "gpgsign", "false")
                    other_path = Path(other.working_tree_dir) / "tracked.txt"
                    other_path.write_text("remote change\n")
                    other.git.add("tracked.txt")
                    other.git.commit("-m", "Remote change")
                    other.git.push()

                    self.assertTrue(self.operations.run("pull"))
                    self.assertEqual(Path(path).read_text(), "remote change\n")
                    self.assertEqual(self.repository.head.commit, other.head.commit)

                    Path(path).write_text("divergent local change\n")
                    self.operations.run("stage", [path])
                    self.operations.run("commit", message="Divergent local change")
                    local_commit = self.repository.head.commit
                    other_path.write_text("divergent remote change\n")
                    other.git.add("tracked.txt")
                    other.git.commit("-m", "Divergent remote change")
                    other.git.push()
                    with self.assertRaises(GitOperationError):
                        self.operations.run("pull")
                    self.assertEqual(self.repository.head.commit, local_commit)
                    with self.assertRaises(GitOperationError):
                        self.operations.run("push")
                    self.assertEqual(remote.commit(branch), other.head.commit)

    def test_remote_operations_without_configuration_report_errors(self):
        path = self.write_file("tracked.txt")
        self.operations.run("stage", [path])
        self.operations.run("commit", message="Initial commit")
        for action in ("push", "pull"):
            with self.subTest(action=action), self.assertRaises(GitOperationError):
                self.operations.run(action)

    def test_fetch_prunes_remote_tracking_branches(self):
        path = self.write_file("tracked.txt")
        self.operations.run("stage", [path])
        self.operations.run("commit", message="Initial fetch source")
        with tempfile.TemporaryDirectory() as directory:
            with Repo.init(Path(directory) / "remote.git", bare=True) as remote:
                self.repository.create_remote("origin", remote.git_dir)
                branch = self.repository.active_branch.name
                self.repository.git.push("--set-upstream", "origin", branch)
                self.assertTrue(any(ref.startswith("origin/") for ref, _ in self.operations.branch_info().remote))
                self.repository.git.push("origin", ":refs/heads/obsolete")
                self.operations.run("fetch")
                self.assertNotIn(
                    ("origin/obsolete", "obsolete"), self.operations.branch_info().remote
                )


class GitExplorerIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        cls.application = QApplication.instance() or QApplication([])

    def setUp(self):
        from src.file_explorer import ExplorerWindow

        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.window = ExplorerWindow(initial_path=self.temporary.name)
        self.addCleanup(self.window.close)

    def test_repository_cues_follow_snapshot_and_clear_on_exit(self):
        from PySide6.QtWidgets import QMenu
        from src.git_operations import GitIconStatus

        self.window.git_overlays._timer.stop()
        snapshot = GitIconStatus(self.temporary.name, {".": "clean"}, "feature/indicator")
        for state in (snapshot, None):
            self.window.git_overlays._completed(self.window.current_path(), state)
            menu = QMenu(self.window)
            self.window._add_git_menu(menu)
            action = menu.actions()[0]
            self.assertEqual(action.icon().isNull(), state is None)
            self.assertEqual(action.font().bold(), state is not None)
            self.assertEqual(self.window.git_status_label.isHidden(), state is None)
            if state is not None:
                self.assertEqual(self.window.git_status_label.text(), "Git: feature/indicator")
                self.assertIn(self.temporary.name, self.window.git_status_label.toolTip())
            else:
                self.assertEqual(self.window.git_status_label.text(), "")

    def test_repository_indicator_detached_head_and_long_branch(self):
        from PySide6.QtCore import Qt
        from src.git_operations import GitIconStatus

        self.window._update_git_repository_indicator(GitIconStatus(self.temporary.name, {}))
        self.assertEqual(self.window.git_status_label.text(), "Git: detached HEAD")
        branch = "feature/" + "long-branch-name-" * 30
        self.window._update_git_repository_indicator(GitIconStatus(self.temporary.name, {}, branch))
        self.assertLess(len(self.window.git_status_label.text()), len(branch))
        self.assertIn(branch, self.window.git_status_label.toolTip())
        self.assertEqual(self.window.git_status_label.textFormat(), Qt.PlainText)

    def test_menu_enables_staging_without_selection(self):
        from PySide6.QtWidgets import QMenu

        menu = QMenu(self.window)
        with patch.object(self.window, "selected_paths", return_value=[]):
            self.window._add_git_menu(menu)
        actions = menu.actions()[0].menu().actions()
        self.assertEqual([action.text() for action in actions[:6]], [
            "Repository Status...", "Staging...", "Unstaging...",
            "Restore...",
            "View Staged Changes...", "Commit Staged Changes...",
        ])
        self.assertEqual(actions[6].text(), "More")
        self.assertEqual(
            [action.text() for action in actions[6].menu().actions()],
            ["Clone Repository...", "Initialize Repository Here..."],
        )
        self.assertTrue(actions[1].isEnabled())
        self.assertTrue(actions[2].isEnabled())
        self.assertTrue(actions[6].isEnabled())

    def test_modified_file_contextual_git_menu_offers_file_diff(self):
        from PySide6.QtWidgets import QMenu
        from src.git_operations import GitIconStatus

        path = Path(self.temporary.name) / "modified.txt"
        path.write_text("changed\n")
        self.window.git_overlays.snapshot = GitIconStatus(
            self.temporary.name, {"modified.txt": "modified"}
        )
        menu = QMenu(self.window)
        with patch.object(self.window, "_start_git_operation") as start:
            self.window._add_git_menu(menu, str(path))
            git_actions = menu.actions()[0].menu().actions()
            diff_action = next(action for action in git_actions if action.text() == "Diff...")
            diff_action.trigger()
        start.assert_called_once_with("file_diff", self.temporary.name, [str(path)])

        self.window.git_overlays.snapshot = GitIconStatus(
            self.temporary.name, {"modified.txt": "clean"}
        )
        menu = QMenu(self.window)
        self.window._add_git_menu(menu, str(path))
        self.assertNotIn("Diff...", [action.text() for action in menu.actions()[0].menu().actions()])

    def test_git_diff_dialog_formats_hunk_line_numbers(self):
        from src.dialogs import GitDiffDialog

        diff = (
            "diff --git a/file.txt b/file.txt\n"
            "index 1111111..2222222 100644\n"
            "--- a/file.txt\n"
            "+++ b/file.txt\n"
            "@@ -4,2 +4,3 @@\n"
            " context\n"
            "-removed\n"
            "+added\n"
            "+new\n"
        )
        dialog = GitDiffDialog(diff, self.window)
        self.addCleanup(dialog.close)

        rendered = dialog.diff_view.toPlainText().splitlines()

        self.assertIn("    4     4   context", rendered)
        self.assertIn("    5        -removed", rendered)
        self.assertIn("          5  +added", rendered)
        self.assertIn("          6  +new", rendered)
        addition = dialog.diff_view.document().findBlockByNumber(rendered.index("          5  +added"))
        addition_formats = addition.layout().formats()
        self.assertTrue(any(
            item.format.background().color().name() == "#e6ffec"
            for item in addition_formats
        ))
        removal = dialog.diff_view.document().findBlockByNumber(rendered.index("    5        -removed"))
        removal_formats = removal.layout().formats()
        self.assertTrue(any(
            item.format.background().color().name() == "#ffebe9"
            for item in removal_formats
        ))

    def test_menu_uses_current_folder_not_selection(self):
        from PySide6.QtWidgets import QMenu

        menu = QMenu(self.window)
        paths = [str(Path(self.temporary.name) / "sample.txt")]
        with patch.object(self.window, "current_path", return_value=self.temporary.name), patch.object(
            self.window, "selected_paths", return_value=paths
        ), patch.object(self.window, "_start_git_operation") as start:
            self.window._add_git_menu(menu)
            menu.actions()[0].menu().actions()[1].trigger()
            start.assert_called_once_with("staging", self.temporary.name, [])
            start.reset_mock()
            menu.actions()[0].menu().actions()[2].trigger()
            start.assert_called_once_with("unstaging", self.temporary.name, [])

    def test_git_clone_dialog_suggests_folder_from_https_and_ssh_urls(self):
        from PySide6.QtTest import QTest
        from src.dialogs import GitCloneDialog

        dialog = GitCloneDialog(self.temporary.name, self.window)
        self.addCleanup(dialog.close)
        for url, folder in (
            ("https://github.com/owner/sample-repository.git", "sample-repository"),
            ("git@github.com:owner/another-repository.git", "another-repository"),
        ):
            with self.subTest(url=url):
                dialog.url_edit.setText(url)
                self.assertEqual(dialog.folder_name_edit.text(), folder)
                self.assertTrue(dialog.checkout_button.isEnabled())
        dialog.folder_name_edit.selectAll()
        QTest.keyClicks(dialog.folder_name_edit, "custom-name")
        dialog.url_edit.setText("https://github.com/owner/changed.git")
        self.assertEqual(dialog.folder_name_edit.text(), "custom-name")

    def test_repository_status_dialog_runs_branch_actions(self):
        from PySide6.QtWidgets import QComboBox, QDialogButtonBox, QLineEdit, QPushButton
        from src.dialogs import GitRepositoryStatusDialog
        from src.git_operations import GitBranchInfo

        calls = []
        branches = GitBranchInfo(
            "main", ["dev", "main"], [("origin/feature/device", "feature/device")]
        )
        dialog = GitRepositoryStatusDialog("On branch main", branches, lambda *args: calls.append(args), self.window)
        self.addCleanup(dialog.close)
        local_combo = dialog.local_branch_combo
        remote_combo = dialog.remote_branch_combo
        self.assertEqual(local_combo.currentText(), "main")
        self.assertEqual(remote_combo.currentText(), "origin/feature/device")
        local_combo.setCurrentText("dev")
        switch_button = next(button for button in dialog.findChildren(QPushButton) if button.text() == "Switch")
        switch_button.click()
        self.assertEqual(calls[-1], ("switch", ["dev"]))
        self.assertFalse(dialog.isVisible())

        dialog = GitRepositoryStatusDialog("On branch main", branches, lambda *args: calls.append(args), self.window)
        self.addCleanup(dialog.close)
        dialog.findChildren(QComboBox)[0].setCurrentText("dev")
        next(button for button in dialog.findChildren(QPushButton) if button.text() == "Switch").click()
        self.assertEqual(calls[-1], ("switch", ["dev"]))

        dialog = GitRepositoryStatusDialog("On branch main", branches, lambda *args: calls.append(args), self.window)
        self.addCleanup(dialog.close)
        next(field for field in dialog.findChildren(QLineEdit) if field is not dialog.status_text).setText("local/device")
        next(
            button for button in dialog.findChildren(QPushButton)
            if button.text() == "Create Tracking Branch"
        ).click()
        self.assertEqual(calls[-1], ("track", ["origin/feature/device", "local/device"]))

        dialog = GitRepositoryStatusDialog("On branch main", branches, lambda *args: calls.append(args), self.window)
        self.addCleanup(dialog.close)
        dialog.new_branch_name.setText("private-work")
        next(button for button in dialog.findChildren(QPushButton) if button.text() == "Create and Switch").click()
        self.assertEqual(calls[-1], ("create_branch", ["private-work"]))

        dialog = GitRepositoryStatusDialog("On branch main", branches, lambda *args: calls.append(args), self.window)
        self.addCleanup(dialog.close)
        buttons = dialog.findChild(QDialogButtonBox).buttons()
        for label, action in (("Fetch", "fetch"), ("Push", "push"), ("Pull", "pull")):
            next(button for button in buttons if button.text() == label).click()
            self.assertEqual(calls[-1], (action, []))

    def test_publish_button_appears_only_for_untracked_local_branch(self):
        from src.dialogs import GitRepositoryStatusDialog
        from src.git_operations import GitBranchInfo

        for upstream, expected_visible in ((None, True), ("origin/main", False)):
            with self.subTest(upstream=upstream):
                calls = []
                branches = GitBranchInfo("git2", ["git2"], [], upstream, ["backup", "origin"])
                dialog = GitRepositoryStatusDialog(
                    "On branch git2", branches, lambda *args: calls.append(args), self.window
                )
                self.addCleanup(dialog.close)
                self.assertEqual(not dialog.publish_group.isHidden(), expected_visible)
                if expected_visible:
                    self.assertEqual(dialog.publish_remote_combo.currentText(), "origin")
                    dialog.publish_remote_combo.setCurrentText("backup")
                    dialog.publish_button.click()
                    self.assertEqual(calls, [("publish", ["backup", "git2"])])

    def test_repository_status_dialog_handles_detached_and_missing_remote_branches(self):
        from PySide6.QtWidgets import QComboBox, QPushButton
        from src.dialogs import GitRepositoryStatusDialog
        from src.git_operations import GitBranchInfo

        dialog = GitRepositoryStatusDialog(
            "HEAD detached", GitBranchInfo(None, ["main"], []), lambda *_: None, self.window
        )
        self.addCleanup(dialog.close)
        self.assertTrue(dialog.local_branch_combo.currentText())
        self.assertTrue(next(button for button in dialog.findChildren(QPushButton) if button.text() == "Switch").isEnabled())
        self.assertFalse(next(
            button for button in dialog.findChildren(QPushButton)
            if button.text() == "Create Tracking Branch"
        ).isEnabled())

    def test_clone_menu_starts_dialog_and_background_operation(self):
        from PySide6.QtWidgets import QDialog, QMenu
        from src.dialogs import GitCloneDialog

        menu = QMenu(self.window)
        with patch.object(self.window, "current_path", return_value=self.temporary.name):
            self.window._add_git_menu(menu)
        more_menu = menu.actions()[0].menu().actions()[6].menu()
        clone_action = more_menu.actions()[0]
        destination = str(Path(self.temporary.name) / "repo")
        with patch.object(GitCloneDialog, "exec", return_value=QDialog.DialogCode.Accepted), patch.object(
            GitCloneDialog, "values", return_value=("https://example.com/repo.git", destination)
        ), patch.object(self.window, "_start_git_operation") as start:
            clone_action.trigger()
        start.assert_called_once_with(
            "clone", self.temporary.name, ["https://example.com/repo.git", destination]
        )
        with patch.object(self.window, "_start_git_operation") as start:
            more_menu.actions()[1].trigger()
        start.assert_called_once_with("init", self.temporary.name, [])

    def test_successful_clone_opens_destination(self):
        from src.file_explorer import _GitWorker

        destination = str(Path(self.temporary.name) / "cloned-repository")
        self.window._git_worker = _GitWorker(
            self.temporary.name, "clone", ["https://example.com/repo.git", destination], ""
        )
        with patch.object(self.window, "navigate_to") as navigate, patch.object(
            self.window, "_show_git_output"
        ) as output:
            self.window._git_operation_finished("Clone complete", True)
        navigate.assert_called_once_with(destination, record_history=True)
        output.assert_called_once_with("Clone complete")

    def test_restore_dialog_modes_selection_and_confirmation(self):
        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import QDialog, QMessageBox, QMenu
        from src.dialogs import GitRestoreDialog
        from src.file_explorer import _GitWorker
        from src.git_operations import GitChange, GitRestoreChanges

        changes = GitRestoreChanges(
            self.temporary.name, [GitChange("work.txt")],
            [GitChange("new.txt", "old.txt")], [], True,
        )
        menu = QMenu(self.window)
        with patch.object(self.window, "_start_git_operation") as start:
            self.window._add_git_menu(menu)
            next(action for action in menu.actions()[0].menu().actions()
                 if action.text() == "Restore...").trigger()
            start.assert_called_once_with("restoring", self.window.current_path(), [])

        def accept_selection(dialog):
            self.assertFalse(dialog.action_button.isEnabled())
            dialog.check_all_button.click()
            self.assertEqual(dialog.selected_paths(), [str(Path(changes.root) / "work.txt")])
            dialog.mode.setCurrentIndex(1)
            self.assertFalse(dialog.action_button.isEnabled())
            dialog.file_list.item(0).setCheckState(Qt.CheckState.Checked)
            return QDialog.Accepted

        for answer in (QMessageBox.No, QMessageBox.Yes):
            self.window._git_worker = _GitWorker(self.temporary.name, "restoring", [], "")
            with patch.object(GitRestoreDialog, "exec", accept_selection), patch(
                "src.file_explorer.QMessageBox.question", return_value=answer
            ), patch.object(self.window, "_start_git_operation") as start:
                self.window._git_operation_finished(changes, True)
                if answer == QMessageBox.No:
                    start.assert_not_called()
                else:
                    start.assert_called_once_with("restore_head", changes.root, [
                        str(Path(changes.root) / "new.txt"), str(Path(changes.root) / "old.txt")
                    ])

        no_head = GitRestoreDialog(GitRestoreChanges(self.temporary.name, [], [], [], False), self.window)
        self.addCleanup(no_head.close)
        self.assertFalse(no_head.mode.model().item(1).isEnabled())
        self.assertFalse(no_head.action_button.isEnabled())

    def test_staging_dialog_separates_sections_and_stages_only_checked_files(self):
        from PySide6.QtCore import Qt
        from src.dialogs import GitStagingDialog
        from src.git_operations import GitChange, GitChanges

        changes = GitChanges(
            self.temporary.name, [GitChange("modified.txt")], [GitChange("new.txt")], [], "feature/device"
        )
        dialog = GitStagingDialog(changes, "stage", self.window)
        self.addCleanup(dialog.close)
        self.assertEqual(dialog.windowTitle(), "Staging - feature/device")
        self.assertEqual(len(dialog.file_lists), 2)
        self.assertEqual(dialog.file_lists[0].item(0).text(), "modified.txt")
        self.assertEqual(dialog.file_lists[1].item(0).text(), "new.txt")
        self.assertEqual(len(dialog.check_all_buttons), 2)
        self.assertEqual(len(dialog.uncheck_all_buttons), 2)
        self.assertTrue(all(button.isEnabled() for button in dialog.check_all_buttons))
        self.assertTrue(all(not button.isEnabled() for button in dialog.uncheck_all_buttons))
        self.assertEqual(dialog.selected_paths(), [])
        self.assertFalse(dialog.action_button.isEnabled())
        dialog.check_all_buttons[0].click()
        self.assertEqual(dialog.selected_paths(), [str(Path(changes.root) / "modified.txt")])
        self.assertFalse(dialog.check_all_buttons[0].isEnabled())
        self.assertTrue(dialog.uncheck_all_buttons[0].isEnabled())
        self.assertTrue(dialog.check_all_buttons[1].isEnabled())
        dialog.file_lists[1].item(0).setCheckState(Qt.CheckState.Checked)
        self.assertEqual(
            set(dialog.selected_paths()),
            {str(Path(changes.root) / "modified.txt"), str(Path(changes.root) / "new.txt")},
        )
        self.assertFalse(dialog.check_all_buttons[1].isEnabled())
        self.assertTrue(dialog.uncheck_all_buttons[1].isEnabled())
        self.assertTrue(dialog.action_button.isEnabled())
        dialog.uncheck_all_buttons[1].click()
        self.assertTrue(dialog.check_all_buttons[1].isEnabled())
        self.assertFalse(dialog.uncheck_all_buttons[1].isEnabled())
        self.assertEqual(dialog.selected_paths(), [str(Path(changes.root) / "modified.txt")])
        self.assertTrue(dialog.action_button.isEnabled())
        dialog.uncheck_all_buttons[0].click()
        self.assertFalse(dialog.action_button.isEnabled())

    def test_unstaging_dialog_unstages_only_checked_files(self):
        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import QLabel
        from src.dialogs import GitStagingDialog
        from src.git_operations import GitChange, GitChanges

        changes = GitChanges(
            self.temporary.name, [], [], [GitChange("keep.txt"), GitChange("unstage.txt")], "git2"
        )
        dialog = GitStagingDialog(changes, "unstage", self.window)
        self.addCleanup(dialog.close)
        self.assertEqual(dialog.windowTitle(), "Unstaging - git2")
        self.assertEqual(len(dialog.file_lists), 1)
        self.assertIn(
            "Staged Files (2), please check files you want to unstage",
            [label.text() for label in dialog.findChildren(QLabel)],
        )
        self.assertEqual(len(dialog.check_all_buttons), 1)
        self.assertEqual(len(dialog.uncheck_all_buttons), 1)
        self.assertTrue(all(
            dialog.file_lists[0].item(row).checkState() == Qt.CheckState.Unchecked for row in range(2)
        ))
        self.assertTrue(dialog.check_all_buttons[0].isEnabled())
        self.assertFalse(dialog.uncheck_all_buttons[0].isEnabled())
        self.assertFalse(dialog.action_button.isEnabled())
        dialog.file_lists[0].item(1).setCheckState(Qt.CheckState.Checked)
        self.assertEqual(dialog.selected_paths(), [str(Path(changes.root) / "unstage.txt")])
        self.assertTrue(dialog.action_button.isEnabled())
        dialog.check_all_buttons[0].click()
        self.assertEqual(
            set(dialog.selected_paths()),
            {str(Path(changes.root) / "keep.txt"), str(Path(changes.root) / "unstage.txt")},
        )
        self.assertFalse(dialog.check_all_buttons[0].isEnabled())
        self.assertTrue(dialog.uncheck_all_buttons[0].isEnabled())
        dialog.uncheck_all_buttons[0].click()
        self.assertEqual(dialog.selected_paths(), [])
        self.assertFalse(dialog.action_button.isEnabled())

    def test_empty_dialogs_do_not_allow_operations(self):
        from src.dialogs import GitStagingDialog
        from src.git_operations import GitChanges

        for action in ("stage", "unstage"):
            with self.subTest(action=action):
                dialog = GitStagingDialog(GitChanges(self.temporary.name, [], [], []), action, self.window)
                self.assertEqual(dialog.selected_paths(), [])
                self.assertFalse(dialog.action_button.isEnabled())
                self.assertEqual(len(dialog.check_all_buttons), 2 if action == "stage" else 1)
                self.assertTrue(all(not button.isEnabled() for button in dialog.check_all_buttons))
                self.assertTrue(all(not button.isEnabled() for button in dialog.uncheck_all_buttons))
                dialog.close()

    def test_dialog_passes_both_rename_paths(self):
        from PySide6.QtCore import Qt
        from src.dialogs import GitStagingDialog
        from src.git_operations import GitChange, GitChanges

        changes = GitChanges(self.temporary.name, [], [], [GitChange("new.txt", "old.txt")])
        dialog = GitStagingDialog(changes, "unstage", self.window)
        self.addCleanup(dialog.close)
        dialog.file_lists[0].item(0).setCheckState(Qt.CheckState.Checked)
        self.assertEqual(dialog.selected_paths(), [
            str(Path(changes.root) / "new.txt"), str(Path(changes.root) / "old.txt")
        ])

    def test_dialog_acceptance_runs_selected_operation_at_repository_root(self):
        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import QDialog
        from src.dialogs import GitStagingDialog
        from src.file_explorer import _GitWorker
        from src.git_operations import GitChange, GitChanges

        changes = GitChanges(self.temporary.name, [GitChange("modified.txt")], [], [GitChange("staged.txt")])
        for action, operation, path in (
            ("staging", "stage", "modified.txt"), ("unstaging", "unstage", "staged.txt")
        ):
            with self.subTest(action=action):
                self.window._git_worker = _GitWorker(self.temporary.name, action, [], "")

                def accept_selection(dialog):
                    dialog.file_lists[0].item(0).setCheckState(
                        Qt.CheckState.Checked
                    )
                    return QDialog.Accepted

                with patch.object(GitStagingDialog, "exec", accept_selection), patch.object(
                    self.window, "_start_git_operation"
                ) as start:
                    self.window._git_operation_finished(changes, True)
                    start.assert_called_once_with(operation, changes.root, [str(Path(changes.root) / path)])

    def test_closing_staging_dialog_does_not_change_index(self):
        from PySide6.QtWidgets import QDialog
        from src.dialogs import GitStagingDialog
        from src.file_explorer import _GitWorker
        from src.git_operations import GitChanges

        self.window._git_worker = _GitWorker(self.temporary.name, "staging", [], "")
        with patch.object(GitStagingDialog, "exec", return_value=QDialog.Rejected), patch.object(
            self.window, "_start_git_operation"
        ) as start:
            self.window._git_operation_finished(GitChanges(self.temporary.name, [], [], []), True)
            start.assert_not_called()

    def test_worker_reports_repository_status_on_gui_thread(self):
        from PySide6.QtCore import QEventLoop, QTimer

        GitOperations(self.temporary.name).run("init")
        loop = QEventLoop()
        timer = QTimer()
        timer.setSingleShot(True)
        timer.timeout.connect(loop.quit)
        with patch.object(self.window, "_show_git_output") as output:
            self.window._start_git_operation("status", self.temporary.name, [])
            self.window._git_worker.signals.completed.connect(loop.quit)
            timer.start(5000)
            loop.exec()
            self.window._git_thread_pool.waitForDone()
            self.application.processEvents()
            output.assert_called_once()
            self.assertIn("No commits yet", output.call_args.args[0])
            self.assertIsNone(self.window._git_worker)

    def test_worker_dialog_workflow_changes_only_chosen_files(self):
        from PySide6.QtCore import QEventLoop, QTimer, Qt
        from src.dialogs import GitStagingDialog

        root = Path(self.temporary.name)
        operations = GitOperations(str(root))
        operations.run("init")
        chosen = root / "chosen.txt"
        untouched = root / "untouched.txt"
        chosen.write_text("chosen content\n")
        untouched.write_text("untouched content\n")
        original_exec = GitStagingDialog.exec

        for action in ("staging", "unstaging"):
            with self.subTest(action=action):
                if action == "unstaging":
                    operations.run("stage", [str(untouched)])
                loop = QEventLoop()
                timer = QTimer()
                timer.setSingleShot(True)
                timer.timeout.connect(loop.quit)

                def apply_dialog(dialog):
                    def select_and_apply():
                        for file_list in dialog.file_lists:
                            for row in range(file_list.count()):
                                item = file_list.item(row)
                                if item.text() == chosen.name:
                                    item.setCheckState(
                                        Qt.CheckState.Checked
                                    )
                        dialog.action_button.click()

                    QTimer.singleShot(0, select_and_apply)
                    return original_exec(dialog)

                with patch.object(GitStagingDialog, "exec", apply_dialog), patch.object(
                    self.window, "_show_git_output", side_effect=lambda output: loop.quit()
                ) as output, patch("src.file_explorer.QMessageBox.warning", side_effect=lambda *args: loop.quit()) as warning:
                    self.window._start_git_operation(action, str(root), [])
                    timer.start(5000)
                    loop.exec()
                    timer.stop()
                    self.window._git_thread_pool.waitForDone()
                    self.application.processEvents()
                    warning.assert_not_called()
                    output.assert_called_once()
                    self.assertIsNone(self.window._git_worker)
                with Repo(root) as repository:
                    self.assertEqual(
                        {entry[0] for entry in repository.index.entries},
                        {chosen.name} if action == "staging" else {untouched.name},
                    )
                self.assertEqual(chosen.read_text(), "chosen content\n")
                self.assertEqual(untouched.read_text(), "untouched content\n")

    def test_output_is_read_only(self):
        from PySide6.QtWidgets import QPlainTextEdit

        self.window._show_git_output("Repository status")
        text = self.window.findChild(QPlainTextEdit)
        self.assertTrue(text.isReadOnly())
        self.assertEqual(text.toPlainText(), "Repository status")

    def test_status_buttons_use_original_repository_after_navigation(self):
        from PySide6.QtWidgets import QDialog, QDialogButtonBox
        from src.file_explorer import _GitWorker

        for label, action in (("Push", "push"), ("Pull", "pull")):
            with self.subTest(action=action):
                self.window._git_worker = _GitWorker(self.temporary.name, "status", [], "")
                self.window._git_operation_finished("Repository status", True)
                dialog = next(
                    child for child in self.window.findChildren(QDialog)
                    if child.windowTitle() == "Repository Status" and child.isVisible()
                )
                buttons = dialog.findChild(QDialogButtonBox).buttons()
                self.assertEqual(
                    {button.text().replace("&", "") for button in buttons},
                    {"Fetch", "Push", "Pull", "Close"},
                )
                with patch.object(self.window, "current_path", return_value="/elsewhere"), patch.object(
                    self.window, "_start_git_operation"
                ) as start:
                    next(button for button in buttons if button.text() == label).click()
                    start.assert_called_once_with(action, self.temporary.name, [])
                self.assertFalse(dialog.isVisible())

    def test_other_git_output_has_only_close_button(self):
        from PySide6.QtWidgets import QDialogButtonBox

        self.window._show_git_output("Commit output")
        buttons = self.window.findChild(QDialogButtonBox).buttons()
        self.assertEqual(len(buttons), 1)
        self.assertEqual(buttons[0].text().replace("&", ""), "Close")


if __name__ == "__main__":
    unittest.main()