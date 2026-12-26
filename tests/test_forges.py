"""Code hosts beside GitHub: a repo's slug on each (models/forge.py), and the GitLab and Bitbucket clients, which answer
as GitHub's does. Their APIs are faked where the clients send requests."""
import subprocess
import unittest
from unittest import mock

from shadowdev.automation import gitops
from shadowdev.automation.verify import CI_CONFIG
from shadowdev.clients import azure, bitbucket, bitbucket_dc, gitea, gitlab
from shadowdev.clients.forges import commit_identity, forge
from shadowdev.clients.refusals import REFUSALS, key
from shadowdev.clients.rest import HTTPError
from shadowdev.config import _git_hosts
from shadowdev.models import forge as hosts

LAB, BUCKET = "gitlab.com/acme/shop/app", "bitbucket.org/acme/app"
AZURE, TEA, CENTER = "dev.azure.com/acme/Web%20Shop/app", "codeberg.org/acme/app", "bb.acme.com/SHOP/app"
SHA = "a" * 40


class Api:
    """Answers requests from `routes`: (method, a part of the path) -> an answer or an exception; records what was sent."""

    def __init__(self, routes: dict):
        self.routes, self.sent = routes, []

    def __call__(self, method, url, headers, body=None, platform="", **kw):
        self.sent.append((method, url, body))
        for (verb, part), answer in self.routes.items():
            if verb == method and part in url:
                if isinstance(answer, Exception):
                    raise answer
                return answer
        raise HTTPError(f"{method} {url}", 404)


class SlugTest(unittest.TestCase):
    def setUp(self):
        hosts.use({"git.acme.com": "gitlab", "github.acme.com": "github", "bb.acme.com": "bitbucket-dc"})
        self.addCleanup(hosts.use, {})

    def test_what_a_developer_pastes(self):
        for pasted, slug in {
                "acme/app": "acme/app", "https://github.com/acme/app.git": "acme/app", "git@github.com:acme/app.git": "acme/app",
                "https://gitlab.com/acme/shop/app": LAB, "git@gitlab.com:acme/shop/app.git": LAB,
                "https://gitlab.com/acme/shop/app/-/tree/main": LAB, "https://bitbucket.org/acme/app/": BUCKET,
                "https://git.acme.com/a/b": "git.acme.com/a/b", "https://GitHub.acme.com/a/b": "github.acme.com/a/b",
                "https://dev.azure.com/acme/Web%20Shop/_git/app": AZURE, "https://acme@dev.azure.com/acme/Web%20Shop/_git/app": AZURE,
                "git@ssh.dev.azure.com:v3/acme/Web%20Shop/app": AZURE, "https://dev.azure.com/acme/_git/app": "dev.azure.com/acme/app/app",
                "https://dev.azure.com/acme/a%2Fb/_git/app": None, "https://codeberg.org/acme/app": TEA,
                "https://bb.acme.com/projects/SHOP/repos/app/browse": CENTER, "https://bb.acme.com/scm/shop/App.git": CENTER,
                "https://bb.acme.com/users/mj/repos/app": "bb.acme.com/~mj/app",
                "https://evil.com/acme/app": None, "https://gitlab.com/acme": None, "gitlab.com/acme/../app": None,
                "https://github.com/a/b/c": None, "../..": None, "https://user:pw@gitlab.com/a/b": None, "a b/c": None}.items():
            with self.subTest(pasted):
                self.assertEqual(hosts.parse_repo(pasted), slug)

    def test_a_pr_s_address_is_read_back(self):
        for slug in ("acme/app", LAB, BUCKET, "git.acme.com/a/b", "github.acme.com/a/b", AZURE, TEA, CENTER, "bb.acme.com/~mj/app"):
            with self.subTest(slug):
                self.assertEqual(hosts.prs_in(f"see {hosts.pr_url(slug, 12)}, please"), [(slug, 12)])

    def test_git_hosts_setting(self):
        self.assertEqual(_git_hosts("Git.acme.com=gitlab, github.acme.com = github"),
                         {"git.acme.com": "gitlab", "github.acme.com": "github"})
        self.assertEqual(_git_hosts("a.acme.com=forgejo,b.acme.com=bitbucket-dc"), {"a.acme.com": "gitea", "b.acme.com": "bitbucket-dc"})
        self.assertEqual(_git_hosts(""), {})
        for bad in ("git.acme.com", "git.acme.com=svn", "https://git.acme.com=gitlab", "gitlab.com=gitlab", "localhost=gitlab"):
            with self.subTest(bad), self.assertRaises(SystemExit):
                _git_hosts(bad)

    def test_what_git_talks_to(self):
        for slug, url in {"acme/app": "https://github.com/acme/app.git", AZURE: "https://dev.azure.com/acme/Web%20Shop/_git/app",
                          CENTER: "https://bb.acme.com/scm/shop/app.git", "bb.acme.com/~mj/app": "https://bb.acme.com/scm/~mj/app.git"}.items():
            self.assertEqual(gitops.repo_url(slug), url)

    def test_what_their_ci_runs_is_never_changed(self):
        for path in (".gitea/workflows/ci.yml", ".forgejo/workflows/x.yaml", "azure-pipelines.yml", "ci/azure-pipelines-release.yml",
                     ".azuredevops/x.yml", ".bitbucket/CODEOWNERS"):
            self.assertTrue(CI_CONFIG.match(path), path)

    def test_only_known_hosts_get_a_client(self):
        self.assertIsInstance(forge("git.acme.com", "t"), gitlab.GitLab)
        with self.assertRaises(RuntimeError):
            forge("evil.com", "t")

    def test_a_client_refuses_a_repo_on_another_host(self):
        api = Api({})
        with mock.patch("shadowdev.clients.gitlab.request_json", api), mock.patch("shadowdev.clients.github.request_json", api):
            for client in (forge("gitlab.com", "t"), forge("github.com", "t"), forge("github.acme.com", "t")):
                with self.subTest(client.host), self.assertRaises(HTTPError):
                    client.comment("git.acme.com/a/b", 1, "hi")
        self.assertEqual(api.sent, [])  # the token went nowhere

    def test_noreply_address_is_the_host_s(self):
        self.assertEqual(commit_identity({"login": "mj", "id": 7, "name": None, "email": None}, "gitlab.com"),
                         ("mj", "7+mj@users.noreply.gitlab.com"))

    def test_git_gives_the_token_only_to_the_repo_s_own_host(self):
        def ask(host: str) -> str:
            env = {"PATH": "/usr/bin:/bin", gitops.TOKEN_ENV: "tok", gitops.HOST_ENV: "gitlab.com", gitops.USER_ENV: "oauth2"}
            return subprocess.run(["git", "-c", "credential.helper=", "-c", f"credential.helper={gitops.CREDENTIAL_HELPER}",
                                   "-c", "core.askPass=true", "credential", "fill"], input=f"protocol=https\nhost={host}\n\n",
                                  env={**env, "GIT_TERMINAL_PROMPT": "0"}, capture_output=True, text=True).stdout
        self.assertIn("username=oauth2\npassword=tok", ask("gitlab.com"))
        self.assertNotIn("tok", ask("github.com"))


class GitLabTest(unittest.TestCase):
    MR = {"iid": 5, "title": "Fix", "description": "why", "web_url": f"https://{LAB}/-/merge_requests/5", "state": "opened",
          "author": {"username": "sara"}, "source_branch": "MAR-1", "target_branch": "main", "sha": SHA, "source_project_id": 1,
          "target_project_id": 1, "diff_refs": {"base_sha": "b", "head_sha": SHA, "start_sha": "b"}, "has_conflicts": False}

    def client(self, routes: dict) -> gitlab.GitLab:
        self.api = Api(routes)
        patch = mock.patch("shadowdev.clients.gitlab.request_json", self.api)
        patch.start()
        self.addCleanup(patch.stop)
        REFUSALS.configure(lambda k: (1, 3600), lambda k: None)
        self.addCleanup(REFUSALS.configure, lambda k: (3, 3600), lambda k: None)
        return gitlab.GitLab("tok")

    def test_a_merge_request_reads_as_a_pr(self):
        pr = self.client({("GET", "/merge_requests/5"): self.MR}).pr(LAB, 5)
        self.assertEqual((pr["number"], pr["state"], pr["user"]["login"], pr["head"], pr["mergeable"]),
                         (5, "open", "sara", {"ref": "MAR-1", "sha": SHA, "repo": {"full_name": LAB}}, True))
        self.assertIn("/projects/acme%2Fshop%2Fapp/merge_requests/5", self.api.sent[0][1])

    def test_a_fork_s_branch_is_not_the_repo_s(self):
        client = self.client({("GET", "/merge_requests"): [{**self.MR, "source_project_id": 9}]})
        self.assertEqual(client.prs_for_branch(LAB, "MAR-1"), [])

    def test_an_open_merge_request_is_said_as_github_does(self):
        with self.assertRaises(HTTPError) as caught:
            self.client({("POST", "/merge_requests"): HTTPError("exists", 409)}).create_pr(LAB, "main", "MAR-1", "t", "b")
        self.assertEqual(caught.exception.status, 422)

    def test_threads_and_who_wrote_in_them(self):
        note = {"system": False, "resolvable": True, "resolved": False, "body": "rename", "created_at": "2026-01-01T00:00:00Z",
                "position": {"new_path": "a.py", "new_line": 3}}
        client = self.client({
            ("GET", "/discussions"): [{"id": "d1", "notes": [{**note, "author": {"username": "sara"}},
                                                             {**note, "author": {"username": "passer"}}]},
                                      {"id": "d2", "notes": [{**note, "position": None, "author": {"username": "sara"}}]}],
            ("GET", "/members/all"): [{"username": "Sara", "access_level": 30}, {"username": "passer", "access_level": 20}],
            ("GET", "/merge_requests/5"): self.MR, ("POST", "/discussions/d1/notes"): {}, ("PUT", "/discussions/d1"): {}})
        state, (thread,) = client.review_threads(LAB, 5)
        self.assertEqual((state, thread["path"], thread["line"], thread["resolved"]), ("OPEN", "a.py", 3, False))
        self.assertEqual([c["association"] for c in thread["comments"]], ["MEMBER", "NONE"])
        client.reply_to_thread(thread["id"], "done")
        client.resolve_thread(thread["id"])
        self.assertEqual([m for m, _, _ in self.api.sent[-2:]], ["POST", "PUT"])

    def test_not_allowed_to_approve_is_not_a_refused_token(self):
        client = self.client({("GET", "/merge_requests/5"): self.MR, ("POST", "/approve"): HTTPError("no", 401)})
        with self.assertRaises(HTTPError) as caught:
            client.create_review(LAB, 5, "APPROVE", "", commit_id=SHA)
        self.assertEqual((caught.exception.status, REFUSALS.blocked(key("tok"))), (403, False))

    def test_a_merge_request_that_moved_on_is_not_approved(self):
        client = self.client({("GET", "/merge_requests/5"): self.MR, ("POST", "/approve"): {}})
        with self.assertRaises(HTTPError):
            client.create_review(LAB, 5, "APPROVE", "", commit_id="c" * 40)
        self.assertEqual([m for m, _, _ in self.api.sent], ["GET"])

    def test_a_diff_with_a_file_left_out_is_refused(self):
        with self.assertRaises(HTTPError) as caught:
            self.client({("GET", "/diffs"): [{"old_path": "a", "new_path": "a", "diff": "", "too_large": True}]}).pr_diff(LAB, 5)
        self.assertEqual(caught.exception.status, 413)

    def test_ci(self):
        job = {"id": 1, "name": "test", "status": "failed", "allow_failure": False}
        client = self.client({("GET", "/pipelines/3/jobs"): [job, {**job, "id": 2, "allow_failure": True}],
                              ("GET", "/pipelines?"): [{"id": 3}],
                              ("GET", "/merge_requests/5"): {**self.MR, "head_pipeline": {"status": "failed"}}})
        self.assertEqual(client.ci_state(LAB, 5), (SHA, "FAILURE"))
        self.assertEqual([r["conclusion"] for r in client.check_runs(LAB, SHA)], ["failure", "neutral"])


class BitbucketTest(unittest.TestCase):
    PR = {"id": 5, "title": "Fix", "summary": {"raw": "why"}, "state": "OPEN", "links": {"html": {"href": f"https://{BUCKET}/pull-requests/5"}},
          "author": {"nickname": "sara", "account_id": "s"},
          "source": {"branch": {"name": "MAR-1"}, "commit": {"hash": SHA[:12]}, "repository": {"full_name": "acme/app"}},
          "destination": {"branch": {"name": "main"}, "commit": {"hash": "b" * 12}}}
    ME = {"nickname": "majid", "account_id": "m"}

    def client(self, routes: dict) -> bitbucket.Bitbucket:
        self.api = Api(routes)
        patch = mock.patch("shadowdev.clients.bitbucket.request_json", self.api)
        patch.start()
        self.addCleanup(patch.stop)
        return bitbucket.Bitbucket("tok")

    def test_a_pr_has_its_whole_commit(self):
        pr = self.client({("GET", "/mergeability"): {"values": [{"type": "git_mergeability_check", "reason": "conflicts"}]},
                          ("GET", "/pullrequests/5"): self.PR, ("GET", "/commit/"): {"hash": SHA}, ("GET", "/user"): self.ME}).pr(BUCKET, 5)
        self.assertEqual((pr["head"], pr["mergeable"], pr["html_url"]),
                         ({"ref": "MAR-1", "sha": SHA, "repo": {"full_name": BUCKET}}, False, hosts.pr_url(BUCKET, 5)))

    def test_someone_with_the_developer_s_nickname_is_not_them(self):
        client = self.client({("GET", "/user"): self.ME})
        self.assertEqual(client._login({"nickname": "majid", "account_id": "m"}), "majid")
        self.assertNotEqual(client._login({"nickname": "Majid", "account_id": "x"}).lower(), "majid")

    def test_threads_on_a_public_repo_count_only_the_workspace_s_members(self):
        def comment(n, who, **more):
            return {"id": n, "user": {"nickname": who, "account_id": who}, "content": {"raw": "x"}, "created_on": f"2026-01-0{n}", **more}
        client = self.client({
            ("GET", "/comments"): {"values": [comment(1, "sara", inline={"path": "a.py", "to": 3}), comment(2, "passer", parent={"id": 1}),
                                              comment(3, "sara")]},
            ("GET", "/members/sara"): {}, ("GET", "/pullrequests/5"): self.PR, ("GET", "/user"): self.ME,
            ("GET", "/repositories/acme/app"): {"is_private": False}})
        _, (thread,) = client.review_threads(BUCKET, 5)
        self.assertEqual((thread["id"], [c["association"] for c in thread["comments"]]), (f"{BUCKET}!5!1", ["MEMBER", "NONE"]))

    def test_the_next_page_is_followed_only_at_the_api(self):
        client = self.client({("GET", "/statuses"): {"values": [{"state": "FAILED", "url": "x"}], "next": "https://evil.com/2.0/x"}})
        self.assertEqual(client.statuses(BUCKET, SHA)[0]["state"], "failure")
        self.assertEqual(len(self.api.sent), 1)

    def test_search(self):
        commit = {"hash": SHA, "message": "Fix the Cart total", "date": "2026-01-01", "author": {"raw": "Sara <s@x>"}}
        client = self.client({("GET", "/search/code"): {"values": [{"file": {"path": "cart.py"}}, {"file": {"path": "cart.py"}}]},
                              ("GET", "/commits/main"): {"values": [commit, {**commit, "message": "Cart"}]},
                              ("GET", "/permissions/repositories"): {}, ("GET", "/user"): self.ME,
                              ("GET", "/repositories/acme/app"): {"mainbranch": {"name": "main"}}})
        self.assertEqual(client.search_code(BUCKET, "cart total"), ["cart.py"])
        self.assertIn("cart+total+repo%3Aapp", self.api.sent[0][1])
        self.assertEqual([c["sha"] for c in client.search_commits(BUCKET, "cart total")], [SHA])

    def test_a_workspace_without_code_search(self):
        self.assertEqual(self.client({}).search_code(BUCKET, "cart"), [])


class Faked(unittest.TestCase):
    """A client of clients/host.py with its API faked."""

    def client(self, build, routes: dict, module: str = "host"):
        self.api = Api(routes)
        for name in {module, "host"}:
            patch = mock.patch(f"shadowdev.clients.{name}.request_json", self.api)
            patch.start()
            self.addCleanup(patch.stop)
        hosts.use({"bb.acme.com": "bitbucket-dc"})
        self.addCleanup(hosts.use, {})
        REFUSALS.configure(lambda k: (1, 3600), lambda k: None)
        self.addCleanup(REFUSALS.configure, lambda k: (3, 3600), lambda k: None)
        return build()

    def sent(self, method: str) -> list[tuple]:
        return [(url, body) for m, url, body in self.api.sent if m == method]


class GiteaTest(Faked):
    PR = {"number": 5, "state": "open", "merged": False, "mergeable": True, "html_url": f"https://{TEA}/pulls/5", "user": {"login": "sara"},
          "head": {"ref": "MAR-1", "sha": SHA, "repo": {"full_name": "acme/app"}}, "base": {"ref": "main", "sha": "b" * 40}}

    def tea(self, routes: dict) -> gitea.Gitea:
        return self.client(lambda: gitea.Gitea("tok"), routes)

    def test_a_branch_s_prs_and_a_fork_s(self):
        fork = {**self.PR, "number": 6, "head": {**self.PR["head"], "repo": {"full_name": "passer/app"}}}
        found = self.tea({("GET", "/pulls?"): [self.PR, fork, {**self.PR, "number": 7, "head": {**self.PR["head"], "ref": "other"}}]})
        self.assertEqual([(p["number"], p["head"]["repo"]["full_name"]) for p in found.prs_for_branch(TEA, "MAR-1")], [(5, TEA)])

    def test_a_draft_is_not_a_conflict(self):
        with mock.patch.object(gitea.time, "sleep"):
            self.assertIsNone(self.tea({("GET", "/pulls/5"): {**self.PR, "mergeable": False, "draft": True}}).pr(TEA, 5)["mergeable"])
            self.assertFalse(self.tea({("GET", "/pulls/5"): {**self.PR, "mergeable": False}}).pr(TEA, 5)["mergeable"])

    def test_threads_replies_and_an_older_server(self):
        said = lambda n, who: {"id": n, "path": "a!b.py", "position": 3, "body": "x", "created_at": f"2026-01-0{n}", "user": {"login": who}}
        routes = {("GET", "/reviews/1/comments"): [said(1, "sara")], ("GET", "/reviews/2/comments"): [said(2, "passer")],
                  ("GET", "/reviews?"): [{"id": n, "comments_count": 1, "state": "COMMENT"} for n in (1, 2)],
                  ("GET", "/pulls/5"): self.PR, ("GET", "/collaborators/sara/permission"): {"permission": "write"},
                  ("GET", "/collaborators/passer/permission"): {"permission": "read"}, ("GET", "/repos/acme/app"): {"private": False},
                  ("POST", "/reviews"): {}}
        client = self.tea(routes)
        state, (thread,) = client.review_threads(TEA, 5)
        self.assertEqual((state, thread["path"], thread["line"], [c["association"] for c in thread["comments"]]),
                         ("OPEN", "a!b.py", 3, ["MEMBER", "NONE"]))
        client.reply_to_thread(thread["id"], "done")  # no replies there: a comment on the same line
        client.resolve_thread(thread["id"])
        self.assertEqual(self.sent("POST")[1][1]["comments"], [{"path": "a!b.py", "body": "done", "new_position": 3, "old_position": 0}])

    def test_verdicts(self):
        review = lambda n, who, state, **more: {"id": n, "user": {"login": who}, "state": state, **more}
        client = self.tea({("GET", "/reviews"): [review(1, "sara", "REQUEST_CHANGES"), review(2, "sara", "APPROVED"),
                                                 review(3, "sara", "COMMENT"), review(4, "li", "APPROVED", dismissed=True)],
                           ("GET", "/repos/acme/app"): {"private": True}})
        self.assertEqual(client.latest_reviews(TEA, 5), [{"author": "sara", "association": "MEMBER", "state": "APPROVED"}])

    def test_ci_counts_its_own_jobs_once(self):
        job = {"id": 9, "name": "test", "status": "completed", "conclusion": "failure"}
        own = "/acme/app/actions/runs/3/jobs/0"
        client = self.tea({("GET", "/actions/runs/3/jobs"): {"jobs": [job]}, ("GET", "/actions/runs?"): {"workflow_runs": [{"id": 3}]},
                           ("GET", "/statuses"): [{"id": 1, "context": "ci / test", "status": "failure", "target_url": own},
                                                  {"id": 2, "context": "lint", "status": "success", "target_url": "https://x"}],
                           ("GET", "/pulls/5"): self.PR})
        self.assertEqual(client.ci_state(TEA, 5), (SHA, "FAILURE"))
        self.assertEqual(([r["conclusion"] for r in client.check_runs(TEA, SHA)], [s["context"] for s in client.statuses(TEA, SHA)]),
                         (["failure"], ["lint"]))


class AzureTest(Faked):
    PR = {"pullRequestId": 5, "status": "active", "title": "Fix", "sourceRefName": "refs/heads/MAR-1", "targetRefName": "refs/heads/main",
          "createdBy": {"uniqueName": "sara@acme.com"}, "mergeStatus": "conflicts", "lastMergeSourceCommit": {"commitId": SHA},
          "lastMergeTargetCommit": {"commitId": "b" * 40}}
    REPO = {"id": "r1", "defaultBranch": "refs/heads/main", "project": {"id": "p1", "visibility": "private"}}

    def repos(self, routes: dict) -> azure.AzureRepos:
        return self.client(lambda: azure.AzureRepos("tok"), {**routes, ("GET", "/repositories/app?"): self.REPO}, "azure")

    def test_a_pr(self):
        pr = self.repos({("GET", "/pullrequests/5"): self.PR}).pr(AZURE, 5)
        self.assertEqual((pr["state"], pr["mergeable"], pr["head"]["ref"], pr["base"], pr["user"]["login"], pr["html_url"]),
                         ("open", False, "MAR-1", {"ref": "main", "sha": "b" * 40}, "sara@acme.com", hosts.pr_url(AZURE, 5)))

    def test_its_sign_in_page_is_a_refused_token(self):
        for answer in (ValueError("html"), HTTPError("moved", 302)):
            with self.subTest(answer), self.assertRaises(HTTPError) as caught:
                self.repos({("GET", "/pullrequests/5"): answer}).pr(AZURE, 5)
            self.assertEqual((caught.exception.status, REFUSALS.blocked(key("tok"))), (401, True))

    def test_who_may_push(self):
        self.assertTrue(self.repos({("GET", "/_apis/permissions/"): {"value": [True]}}).can_push(AZURE))
        self.assertFalse(self.repos({("GET", "/_apis/permissions/"): {"value": [False]}}).can_push(AZURE))
        for status, may in (("succeededNonExistentRef", True), ("writePermissionRequired", False)):  # a token that may not ask
            client = self.repos({("GET", "/_apis/permissions/"): HTTPError("no", 401),
                                 ("POST", "/refs"): {"value": [{"updateStatus": status}]}})
            self.assertEqual((client.can_push(AZURE), REFUSALS.blocked(key("tok"))), (may, False))

    def test_the_diff_is_made_from_the_files(self):
        files = {("a.py", "c" * 40): "one\ntwo\n", ("a.py", SHA): "one\n2\n", ("new.py", SHA): "hi\n", ("gone.py", "c" * 40): "bye\n"}
        client = self.repos({("GET", "/pullrequests/5"): self.PR, ("GET", "/diffs/commits"): {"commonCommit": "c" * 40, "changes": [
            {"changeType": "edit", "item": {"path": "/a.py"}}, {"changeType": "add", "item": {"path": "/new.py"}},
            {"changeType": "delete", "item": {"path": "/gone.py"}}, {"changeType": "edit", "item": {"path": "/", "isFolder": True}}]}})
        with mock.patch.object(client, "file_text", side_effect=lambda repo, path, commit, size: files[path, commit]):
            diff = client.pr_diff(AZURE, 5)
        self.assertIn("--- a/a.py\n+++ b/a.py\n@@ -1,2 +1,2 @@\n one\n-two\n+2\n", diff)
        self.assertIn("--- /dev/null\n+++ b/new.py\n", diff)
        self.assertIn("--- a/gone.py\n+++ /dev/null\n", diff)

    def test_threads(self):
        said = lambda n, **more: {"id": n, "commentType": "text", "content": "x", "publishedDate": f"2026-01-0{n}T00:00:00.5Z",
                                  "author": {"uniqueName": "li@acme.com"}, **more}
        client = self.repos({("GET", "/threads"): {"value": [
            {"id": 7, "status": "active", "threadContext": {"filePath": "/a.py", "rightFileStart": {"line": 3}},
             "comments": [said(1), said(2, isDeleted=True)]},
            {"id": 8, "comments": [said(1, commentType="system")], "threadContext": {"filePath": "/a.py"}},
            {"id": 9, "comments": [said(1)]}]},
            ("GET", "/pullrequests/5"): self.PR, ("POST", "/threads/7/comments"): {}, ("PATCH", "/threads/7"): {}})
        state, (thread,) = client.review_threads(AZURE, 5)
        self.assertEqual((state, thread["path"], thread["line"], thread["resolved"], thread["comments"]), ("OPEN", "a.py", 3, False, [
            {"author": "li@acme.com", "association": "MEMBER", "body": "x", "at": "2026-01-01T00:00:00.500Z"}]))
        client.reply_to_thread(thread["id"], "done")
        client.resolve_thread(thread["id"])
        self.assertEqual((self.sent("POST")[0][1]["parentCommentId"], self.sent("PATCH")[0][1]), (1, {"status": "fixed"}))

    def test_a_failed_build_s_steps(self):
        build = {"id": 3, "definition": {"id": 1, "name": "CI"}, "status": "completed", "result": "failed",
                 "triggerInfo": {"pr.sourceSha": SHA}}
        client = self.repos({("GET", "/timeline"): {"records": [{"type": "Task", "name": "Tests", "result": "failed", "log": {"id": 12}},
                                                                {"type": "Job", "name": "Job", "result": "failed", "log": {"id": 13}}]},
                             ("GET", "/build/builds?"): {"value": [build, {**build, "id": 2, "result": "succeeded"}]},
                             ("GET", "/statuses"): {"value": []}, ("GET", "/pullrequests/5"): self.PR})
        self.assertEqual(client.ci_state(AZURE, 5), (SHA, "FAILURE"))
        self.assertEqual([(r["id"], r["name"], r["conclusion"]) for r in client.check_runs(AZURE, SHA)], [("3!12", "CI: Tests", "failure")])


class BitbucketDCTest(Faked):
    PR = {"id": 5, "state": "OPEN", "title": "Fix", "author": {"user": {"name": "sara"}},
          "fromRef": {"displayId": "MAR-1", "latestCommit": SHA, "repository": {"id": 1}},
          "toRef": {"displayId": "main", "latestCommit": "b" * 40, "repository": {"id": 1}},
          "reviewers": [{"user": {"name": "li"}, "status": "NEEDS_WORK"}, {"user": {"name": "mo"}, "status": "UNAPPROVED"}]}
    REPO = {("GET", "/rest/api/1.0/repos?"): {"values": [{"slug": "app", "project": {"key": "SHOP"}}]},
            ("GET", "/default-branch"): {"displayId": "main"},
            ("GET", "/projects/SHOP/repos/app"): {"public": False}}

    def center(self, routes: dict) -> bitbucket_dc.BitbucketDC:
        who = mock.patch.object(bitbucket_dc, "request", return_value=({}, {"X-AUSERNAME": "majid"}))
        who.start()
        self.addCleanup(who.stop)
        return self.client(lambda: bitbucket_dc.BitbucketDC("tok", "bb.acme.com"), {**routes, **self.REPO})

    def test_whose_token_it_is(self):
        found = [{"name": "majid2", "slug": "m2"}, {"name": "Majid", "slug": "majid", "id": 7}]
        client = self.center({("GET", "/users?"): {"values": found}})
        self.assertEqual((client.user()["login"], client.user()["id"]), ("Majid", 7))
        with mock.patch.object(bitbucket_dc, "request", return_value=({}, {})), self.assertRaises(HTTPError):
            bitbucket_dc.BitbucketDC("other", "bb.acme.com").user()

    def test_a_pr_and_its_verdicts(self):
        client = self.center({("GET", "/pull-requests/5/merge"): {"conflicted": True}, ("GET", "/pull-requests/5"): self.PR})
        pr = client.pr(CENTER, 5)
        self.assertEqual((pr["mergeable"], pr["head"]["repo"]["full_name"], pr["html_url"]), (False, CENTER, hosts.pr_url(CENTER, 5)))
        self.assertEqual(client.latest_reviews(CENTER, 5), [{"author": "li", "association": "MEMBER", "state": "CHANGES_REQUESTED"}])
        self.assertTrue(client.can_push(CENTER))

    def test_threads_with_their_replies(self):
        said = lambda n, who, **more: {"id": n, "text": "x", "author": {"name": who}, "createdDate": n * 1000, **more}
        client = self.center({("GET", "/activities"): {"values": [
            {"action": "COMMENTED", "commentAnchor": {"path": "a.py", "line": 3}, "comment": said(1, "li", comments=[said(2, "sara")])},
            {"action": "COMMENTED", "comment": said(3, "li")}, {"action": "APPROVED"}]}, ("GET", "/comments/1"): {"version": 4},
            ("GET", "/pull-requests/5"): self.PR, ("POST", "/comments"): {}, ("PUT", "/comments/1"): {}})
        _, (thread,) = client.review_threads(CENTER, 5)
        self.assertEqual([(c["author"], c["at"]) for c in thread["comments"]],
                         [("li", "1970-01-01T00:00:01.000Z"), ("sara", "1970-01-01T00:00:02.000Z")])
        client.reply_to_thread(thread["id"], "done")
        client.resolve_thread(thread["id"])
        self.assertEqual((self.sent("POST")[0][1], self.sent("PUT")[0][1]),
                         ({"text": "done", "parent": {"id": 1}}, {"version": 4, "threadResolved": True}))

    def test_git_signs_in_as_the_token_s_owner(self):
        self.center({})
        with mock.patch.object(gitops, "git_user", return_value="majid"), mock.patch.object(gitops, "_run", return_value="") as run:
            gitops.remote_branches(CENTER, "tok")
        self.assertEqual(run.call_args.kwargs[gitops.USER_ENV], "majid")


if __name__ == "__main__":
    unittest.main()
