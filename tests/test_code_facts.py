"""What the Slack assistant reads of a repo's files (services/code_facts.py): read only, a few files, no secrets."""
import unittest
from unittest import mock

from shadowdev.clients import github as github_client
from shadowdev.clients.github import GitHub
from shadowdev.clients.rest import HTTPError
from shadowdev.services import code_facts
from shadowdev.services.code_facts import hide_secrets, matches, read_code, terms, tokens

FILES = {"services/app/shared/file_validation.py": "FIXED_ENTITY_MAX_SIZE_MB: int = 20\nOTHER = 1\n",
         "fe/shared/constants/fileConstraints.ts": "export const MAX_FILE_SIZE_20MB = 20 * BYTES_PER_MB\nexport const x = 1\n",
         "services/app/config.py": "MAX_FILE_SIZE_MB: int = 50\nDEBUG = False\n",
         "tests/test_file_validation.py": "max file size 20 in a test\n",
         "node_modules/lib/file-size.js": "max file size\n", "docs/readme.md": "nothing here", ".env": "TOKEN=abc",
         "config/secrets.yml": "max file size: 1", "application.yml": "upload:\n  max-size: 10MB\n  password: hunter2\n",
         "pom.xml": "<project/>", "big.txt": "max file size"}


def client(files=FILES, ref_exists=True):
    github = mock.Mock()
    github.default_branch.return_value = "main"
    github.ref_commit.side_effect = lambda repo, ref: "c0ffee" if ref_exists else None
    github.files.return_value = ([{"path": p, "size": 10_000_000 if p == "big.txt" else len(t)} for p, t in files.items()], False)
    github.file_text.side_effect = lambda repo, path, commit, limit: files[path]
    github.search_code.return_value = []
    return github


class TermsTest(unittest.TestCase):
    def test_identifiers_are_split_into_their_parts_and_a_question_loses_its_filler(self):
        self.assertEqual(tokens("MAX_FILE_SIZE_MB maxFileSizeMb max-file.size"),
                         ["max", "file", "size", "mb"] * 2 + ["max", "file", "size"])
        self.assertEqual(terms("What is the maximum file size we can upload?"), ["maximum", "file", "size", "upload"])
        self.assertEqual(matches(tokens("MAX_FILE_SIZE_MB = 20"), terms("maximum file size upload")), 3)  # max ~ maximum
        self.assertEqual(matches(tokens("def upload(f): pass"), terms("maximum file size")), 0)


class ReadCodeTest(unittest.TestCase):
    def test_the_lines_that_have_the_words_are_shown_of_the_files_whose_paths_have_them(self):
        github = client()
        text = "\n".join(read_code(github, "acme/svc", "release/15", [], "maximum file size upload"))
        github.ref_commit.assert_called_once_with("acme/svc", "release/15")
        self.assertTrue(text.startswith("Code of acme/svc at release/15, for 'maximum file size upload':"))
        for line in ("File services/app/shared/file_validation.py:", "L1: FIXED_ENTITY_MAX_SIZE_MB: int = 20",
                     "File fe/shared/constants/fileConstraints.ts:", "L1: export const MAX_FILE_SIZE_20MB = 20 * BYTES_PER_MB"):
            self.assertIn(line, text)
        self.assertNotIn("OTHER = 1", text)  # only the lines that match
        self.assertNotIn("node_modules", text)  # vendored code is not looked at
        self.assertLess(text.index("services/app/shared/file_validation.py"), text.index("test_file_validation.py")
                        if "test_file_validation.py" in text else len(text))  # a test file comes after, if at all

    def test_a_file_named_outright_shows_its_start_when_no_line_has_the_words(self):
        text = "\n".join(read_code(client(), "acme/svc", "main", ["application.yml"], "zzzz"))
        self.assertIn("File application.yml:", text)
        self.assertIn("max-size: 10MB", text)

    def test_secrets_are_never_read_or_shown(self):
        github = client()
        text = "\n".join(read_code(github, "acme/svc", "main", ["application.yml", ".env", "secrets.yml", "big.txt"],
                                  "password"))
        self.assertIn("password: <hidden>", text)
        self.assertNotIn("hunter2", text)
        read_paths = [call.args[1] for call in github.file_text.call_args_list]
        for path in (".env", "config/secrets.yml", "big.txt"):  # secret files, and one that is too big
            self.assertNotIn(path, read_paths)

    def test_hide_secrets_hides_values_after_secret_names_and_known_tokens_and_keys(self):
        text = hide_secrets("api_key = abc123\nname: ok\nghp_" + "a" * 36 + "\n-----BEGIN PRIVATE KEY-----\n\"token\": \"x\"\nlimit: 5")
        self.assertEqual(text.splitlines(), ["api_key = <hidden>", "name: ok", "<hidden>", "<hidden>", "\"token\": <hidden>", "limit: 5"])

    def test_the_files_looked_at_and_the_text_shown_are_bounded(self):
        files = {f"d{n}/upload_file_size.py": "MAX_FILE_SIZE = 1\n" * 40 for n in range(60)}
        github = client(files)
        lines = read_code(github, "acme/svc", "main", [], "max file size", total=1000)
        self.assertLessEqual(github.file_text.call_count, code_facts.MAX_SCAN)
        self.assertLessEqual(sum(len(line) for line in lines[1:]), 1000)
        self.assertLessEqual(sum(line.startswith("File ") for block in lines[1:] for line in block.splitlines()), code_facts.MAX_SHOWN)

    def test_code_search_adds_files_that_exist_at_the_ref_only(self):
        github = client()
        github.search_code.return_value = ["pom.xml", "gone/at/this/ref.java"]
        text = "\n".join(read_code(github, "acme/svc", "main", [], "upload limit"))
        github.search_code.assert_called_once_with("acme/svc", "upload limit")
        self.assertNotIn("gone/at/this", text)
        self.assertIn("pom.xml", [call.args[1] for call in github.file_text.call_args_list])

    def test_a_missing_ref_a_github_error_and_no_match_are_said_not_raised(self):
        self.assertEqual(read_code(client(ref_exists=False), "acme/svc", "release/99", [], "a b"),
                         ["Code of acme/svc: there is no branch, tag or commit release/99."])
        github = client()
        github.files.side_effect = HTTPError("GitHub 403", 403)
        self.assertIn("could not be read", read_code(github, "acme/svc", "main", [], "a b")[0])
        github = client()
        github.search_code.side_effect = HTTPError("GitHub 422", 422)  # the paths still count
        self.assertIn("MAX_FILE_SIZE_MB", "\n".join(read_code(github, "acme/svc", "main", [], "max file size")))
        github = client()
        github.file_text.side_effect = HTTPError("GitHub 500", 500)  # a file that can't be read is left out
        self.assertIn("nothing matched", read_code(github, "acme/svc", "main", [], "max file size")[-1])
        self.assertIn("nothing matched", read_code(client(), "acme/svc", "", [], "zzzz yyyy")[-1])
        client().default_branch.assert_not_called()


class GitHubReadingTest(unittest.TestCase):
    """The calls it makes, with GitHub's answers faked."""

    @staticmethod
    def asked(answers):
        calls = []

        def fake(method, url, headers, body=None, label=""):
            calls.append(url.split("api.github.com")[1])
            answer = answers.get(calls[-1])
            if isinstance(answer, Exception):
                raise answer
            return answer
        return calls, mock.patch.object(github_client, "request_json", fake)

    def test_a_branch_a_tag_and_a_commit_are_each_found_by_the_ref_with_its_slashes(self):
        calls, patched = self.asked({
            "/repos/acme/svc/git/ref/heads/release/15": {"object": {"type": "commit", "sha": "aaa"}},
            "/repos/acme/svc/git/ref/heads/v1": HTTPError("none", 404),
            "/repos/acme/svc/git/ref/tags/v1": {"object": {"type": "tag", "sha": "t1"}},
            "/repos/acme/svc/git/tags/t1": {"object": {"sha": "bbb"}},
            "/repos/acme/svc/git/ref/heads/nope": HTTPError("none", 404),
            "/repos/acme/svc/git/ref/tags/nope": HTTPError("none", 404)})
        with patched:
            github = GitHub("tok")
            self.assertEqual(github.ref_commit("acme/svc", "release/15"), "aaa")
            self.assertEqual(github.ref_commit("acme/svc", "v1"), "bbb")  # an annotated tag: its commit
            self.assertIsNone(github.ref_commit("acme/svc", "nope"))
            self.assertEqual(github.ref_commit("acme/svc", "a" * 40), "a" * 40)  # a commit: itself, nothing asked
        self.assertNotIn("/repos/acme/svc/git/ref/heads/" + "a" * 40, calls)

    def test_files_are_listed_and_one_is_read_as_text_unless_it_is_big_or_binary(self):
        import base64
        text = base64.b64encode(b"limit: 10\n").decode()
        calls, patched = self.asked({
            "/repos/acme/svc/git/trees/c1?recursive=1": {"truncated": True, "tree": [
                {"type": "blob", "path": "a/b.yml", "size": 4}, {"type": "tree", "path": "a"}]},
            "/repos/acme/svc/contents/a/b%20c.yml?ref=c1": {"encoding": "base64", "size": 11, "content": text},
            "/repos/acme/svc/contents/big?ref=c1": {"encoding": "base64", "size": 10**7, "content": text},
            "/repos/acme/svc/contents/bin?ref=c1": {"encoding": "base64", "size": 3,
                                                     "content": base64.b64encode(b"a\0b").decode()},
            "/repos/acme/svc/contents/dir?ref=c1": [{"name": "x"}]})
        with patched:
            github = GitHub("tok")
            self.assertEqual(github.files("acme/svc", "c1"), ([{"path": "a/b.yml", "size": 4}], True))
            self.assertEqual(github.file_text("acme/svc", "a/b c.yml", "c1", 1000), "limit: 10\n")
            self.assertIsNone(github.file_text("acme/svc", "big", "c1", 1000))
            self.assertIsNone(github.file_text("acme/svc", "bin", "c1", 1000))
            self.assertIsNone(github.file_text("acme/svc", "dir", "c1", 1000))


if __name__ == "__main__":
    unittest.main()
