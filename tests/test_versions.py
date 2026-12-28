import io
import json
import os
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

from secure_mlops import versions

ROOT = Path(__file__).resolve().parents[1]


class FakeResponse:
    def __init__(self, payload):
        self.payload = payload

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self, *args):
        return json.dumps(self.payload).encode()


def serving(routes):
    """A urlopen stand-in: the payload whose path ends the requested URL, else an unreachable API. Also returns the requests seen."""
    seen = []

    def urlopen(request, timeout=None):
        seen.append(request)
        for suffix, payload in routes.items():
            if request.full_url.endswith(suffix):
                return FakeResponse(payload)
        raise OSError(f"no route for {request.full_url}")
    return urlopen, seen


class GithubApiTests(unittest.TestCase):
    LATEST = {"tag_name": "v1.2.3", "published_at": "2026-10-20T08:00:00Z"}
    LISTING = [LATEST]

    def read(self, routes, env=None):
        urlopen, seen = serving(routes)
        with mock.patch.dict(os.environ, env or {}, clear=True), mock.patch.object(versions.urllib.request, "urlopen", urlopen):
            return versions.github_latest("o/r"), seen

    def test_the_latest_release_carries_its_tag_and_publish_date(self):
        release, _ = self.read({"/repos/o/r/releases?per_page=50": self.LISTING})
        self.assertEqual(release, versions.Release("v1.2.3", date(2026, 10, 20)))

    def test_a_release_candidate_marked_latest_is_not_the_latest_release(self):
        rc = {"tag_name": "v0.33.0rc3", "published_at": "2026-11-02T08:00:00Z", "prerelease": False}
        stable = {"tag_name": "v0.32.0", "published_at": "2026-10-18T08:00:00Z", "prerelease": False}
        older = {"tag_name": "v0.31.0", "published_at": "2026-10-05T08:00:00Z", "prerelease": False}
        release, _ = self.read({"/releases?per_page=50": [rc, stable, older]})
        self.assertEqual(release, versions.Release("v0.32.0", date(2026, 10, 18)))

    def test_drafts_and_prereleases_are_skipped(self):
        listing = [{"tag_name": "v2.0.0", "published_at": "2026-10-30T08:00:00Z", "draft": True},
                   {"tag_name": "v1.9.0", "published_at": "2026-10-29T08:00:00Z", "prerelease": True},
                   {"tag_name": "v1.8.0", "published_at": "2026-10-01T08:00:00Z"}]
        release, _ = self.read({"/releases?per_page=50": listing})
        self.assertEqual(release.tag, "v1.8.0")

    def test_the_highest_version_wins_over_a_later_backport(self):
        listing = [{"tag_name": "v1.20.5", "published_at": "2026-11-01T08:00:00Z"},
                   {"tag_name": "v1.21.0", "published_at": "2026-10-20T08:00:00Z"}]
        release, _ = self.read({"/releases?per_page=50": listing})
        self.assertEqual(release.tag, "v1.21.0")

    def test_a_repository_without_a_plain_release_falls_back_to_the_latest_endpoint(self):
        listing = [{"tag_name": "release-2026.10", "published_at": "2026-10-01T08:00:00Z"}]
        release, seen = self.read({"/releases?per_page=50": listing, "/releases/latest": self.LATEST})
        self.assertEqual(release.tag, "v1.2.3")
        self.assertEqual(len(seen), 2)

    def test_an_unexpected_answer_is_a_versions_error(self):
        urlopen, _ = serving({"/releases?per_page=50": {"message": "Not Found"}})
        with mock.patch.object(versions.urllib.request, "urlopen", urlopen):
            with self.assertRaisesRegex(versions.VersionsError, "latest release"):
                versions.github_latest("o/r")

    def test_a_token_raises_the_rate_limit_and_none_sends_no_header(self):
        _, seen = self.read({"/releases?per_page=50": self.LISTING}, env={"GH_TOKEN": "t0k"})
        self.assertEqual(seen[0].get_header("Authorization"), "Bearer t0k")
        _, seen = self.read({"/releases?per_page=50": self.LISTING})
        self.assertIsNone(seen[0].get_header("Authorization"))

    def test_the_release_notes_come_back_as_text(self):
        urlopen, _ = serving({"/releases/tags/v1.2.3": {"body": "notes"}})
        with mock.patch.object(versions.urllib.request, "urlopen", urlopen):
            self.assertEqual(versions.github_release_body("o/r", "v1.2.3"), "notes")

    def test_an_unreachable_api_is_a_versions_error_for_both_lookups(self):
        urlopen, _ = serving({})
        with mock.patch.object(versions.urllib.request, "urlopen", urlopen):
            with self.assertRaisesRegex(versions.VersionsError, "latest release"):
                versions.github_latest("o/r")
            with self.assertRaisesRegex(versions.VersionsError, "release notes"):
                versions.github_release_body("o/r", "v1.2.3")


class VersionsTests(unittest.TestCase):
    def test_every_release_pin_in_versions_env_is_mapped_to_its_repository(self):
        pins = versions.load_pins(ROOT / "deploy/versions.env")
        release_pins = {k for k, v in pins.items() if versions.SEMVER.match(v)}
        self.assertEqual(release_pins - set(versions.COMPONENTS), set(), "add the component's repository to COMPONENTS")
        self.assertEqual(set(versions.COMPONENTS) - set(pins), set(), "COMPONENTS names a pin that versions.env lost")

    def test_every_pin_is_compared_or_says_why_not(self):
        # a new line in versions.env has to be mapped to the repository that releases it, or listed with its reason
        pins = versions.load_pins(ROOT / "deploy/versions.env")
        self.assertEqual(set(pins), set(versions.COMPONENTS) | set(versions.NOT_COMPARED))
        self.assertEqual(set(versions.COMPONENTS) & set(versions.NOT_COMPARED), set())

    def test_compare_names_the_largest_part_that_moved(self):
        self.assertEqual(versions.compare("v1.2.3", "v1.2.3"), "current")
        self.assertEqual(versions.compare("v1.2.3", "v1.2.4"), "patch")
        self.assertEqual(versions.compare("v1.2.3", "v1.3.0"), "minor")
        self.assertEqual(versions.compare("v1.2.3", "v2.0.0"), "major")
        self.assertEqual(versions.compare("0.13.5", "0.13.4"), "current")             # a pin ahead of "latest" is fine
        with self.assertRaises(versions.VersionsError):
            versions.compare("v1.2", "v1.2.3")

    def test_report_and_markdown_from_a_fake_upstream(self):
        latest = {"kyverno/kyverno": "v1.19.2", "helm/helm": "v4.3.1", "astral-sh/uv": "0.13.5"}
        pins = {"KYVERNO_VERSION": "v1.19.1", "HELM_VERSION": "v4.3.1", "UV_VERSION": "0.13.5", "REGISTRY": "kind-registry:5000"}
        rows = versions.report(pins, fetch=lambda repo: latest[repo])
        self.assertEqual([(r.component, r.status) for r in rows],
                         [("KYVERNO_VERSION", "patch"), ("HELM_VERSION", "current"), ("UV_VERSION", "current")])
        text = versions.markdown(rows)
        self.assertIn("1 of 3 behind upstream", text)
        self.assertIn("| KYVERNO_VERSION ([kyverno/kyverno](https://github.com/kyverno/kyverno/releases)) | v1.19.1 | v1.19.2 | **patch behind** |", text)
        self.assertIn("all 2 current", versions.markdown([r for r in rows if not r.behind]))
        self.assertIn("Not compared: KIND_NODE_IMAGE (pinned by digest", text)     # the reader sees what the table leaves out

    def test_a_failing_upstream_is_an_error_not_a_silent_current(self):
        def fetch(repo):
            raise versions.VersionsError(f"{repo}: boom")
        with self.assertRaises(versions.VersionsError):
            versions.report({"HELM_VERSION": "v4.3.1"}, fetch=fetch)

    def test_a_newer_release_waits_two_weeks_before_it_counts(self):
        upstream = {"cert-manager/cert-manager": versions.Release("v1.21.3", date(2026, 10, 23)),
                    "astral-sh/uv": versions.Release("0.13.6", date(2026, 10, 27)),
                    "kyverno/kyverno": versions.Release("v1.19.2", date(2026, 9, 30))}
        pins = {"CERT_MANAGER_VERSION": "v1.20.4", "UV_VERSION": "0.13.5", "KYVERNO_VERSION": "v1.19.1"}
        rows = {r.component: r for r in versions.report(pins, fetch=upstream.get, today=date(2026, 10, 27))}
        self.assertTrue(rows["CERT_MANAGER_VERSION"].too_new)
        self.assertEqual(rows["CERT_MANAGER_VERSION"].adoptable_on, date(2026, 11, 6))
        self.assertTrue(rows["UV_VERSION"].too_new)
        self.assertFalse(rows["KYVERNO_VERSION"].too_new)                              # 27 days old: adopt it
        text = versions.markdown(list(rows.values()))
        self.assertIn("3 of 3 behind upstream, 2 of them too new to adopt yet", text)
        self.assertIn("| v1.20.4 | v1.21.3 | minor behind; published 2026-10-23, adoptable from 2026-11-06 |", text)
        self.assertIn("| v1.19.1 | v1.19.2 | **patch behind** |", text)
        later = {r.component: r for r in versions.report(pins, fetch=upstream.get, today=date(2026, 11, 6))}
        self.assertFalse(later["CERT_MANAGER_VERSION"].too_new)                        # the day it turns 14 days old

    def test_json_spells_out_each_decision(self):
        upstream = {"cert-manager/cert-manager": versions.Release("v1.21.3", date(2026, 10, 23)),
                    "kyverno/kyverno": versions.Release("v1.19.2", date(2026, 9, 30)),
                    "helm/helm": versions.Release("v4.3.1", date(2026, 9, 1))}
        pins = {"CERT_MANAGER_VERSION": "v1.20.4", "KYVERNO_VERSION": "v1.19.1", "HELM_VERSION": "v4.3.1"}
        data = {d["component"]: d for d in versions.as_json(versions.report(pins, fetch=upstream.get, today=date(2026, 10, 27)))}
        self.assertEqual(data["CERT_MANAGER_VERSION"], {
            "component": "CERT_MANAGER_VERSION", "repository": "cert-manager/cert-manager", "pinned": "v1.20.4",
            "latest": "v1.21.3", "status": "minor", "published": "2026-10-23", "adoptable_on": "2026-11-06",
            "too_new": True, "adopt_now": False, "pinned_early": False, "pinned_published": None,
            "pinned_adoptable_on": None, "ready": None, "ready_published": None})
        self.assertTrue(data["KYVERNO_VERSION"]["adopt_now"])
        self.assertFalse(data["HELM_VERSION"]["adopt_now"])                             # current: nothing to adopt

    def test_a_pin_bumped_to_a_release_younger_than_two_weeks_is_flagged_not_current(self):
        # a pin equal to the latest release read "current" whatever its age, so a bump to a release published the day
        # before passed the check that is there to hold such releases back
        upstream = {"helm/helm": versions.Release("v4.3.1", date(2026, 10, 20)),
                    "astral-sh/uv": versions.Release("0.13.6", date(2026, 9, 1))}
        pins = {"HELM_VERSION": "v4.3.1", "UV_VERSION": "0.13.6"}
        rows = {r.component: r for r in versions.report(pins, fetch=upstream.get, today=date(2026, 10, 27))}
        self.assertTrue(rows["HELM_VERSION"].pinned_early)
        self.assertFalse(rows["UV_VERSION"].pinned_early)
        self.assertFalse(rows["HELM_VERSION"].behind)
        text = versions.markdown(list(rows.values()))
        self.assertIn("1 pinned before it was 14 days old", text)
        self.assertIn("| v4.3.1 | v4.3.1 | **pinned early**: published 2026-10-20, adoptable from 2026-11-03 |", text)
        self.assertTrue({d["component"]: d for d in versions.as_json(list(rows.values()))}["HELM_VERSION"]["pinned_early"])
        later = versions.report(pins, fetch=upstream.get, today=date(2026, 11, 3))
        self.assertFalse(any(r.pinned_early for r in later))
        self.assertIn("all 2 current", versions.markdown(later))

    def test_a_pin_bumped_early_stays_flagged_once_a_newer_release_is_out(self):
        # pinned_early compared the pin with the latest release only, so a pin bumped to a two-day-old release was
        # forgotten the moment its next patch came out: both too new, --strict passed and nothing named the early pin
        upstream = [versions.Release("v4.3.2", date(2026, 10, 26)), versions.Release("v4.3.1", date(2026, 10, 25)),
                    versions.Release("v4.3.0", date(2026, 9, 1))]
        rows = versions.report({"HELM_VERSION": "v4.3.1"}, fetch=lambda repo: upstream[0], today=date(2026, 10, 27),
                               fetch_all=lambda repo: upstream)
        self.assertTrue(rows[0].too_new)
        self.assertTrue(rows[0].pinned_early)
        self.assertEqual(rows[0].pinned_on, date(2026, 10, 25))
        text = versions.markdown(rows)
        self.assertIn("1 pinned before it was 14 days old", text)
        self.assertIn("| v4.3.1 | v4.3.2 | **pinned early**: published 2026-10-25, adoptable from 2026-11-08; patch behind; "
                      "published 2026-10-26, adoptable from 2026-11-09 |", text)
        aged = versions.report({"HELM_VERSION": "v4.3.0"}, fetch=lambda repo: upstream[0], today=date(2026, 10, 27),
                               fetch_all=lambda repo: upstream)
        self.assertFalse(aged[0].pinned_early)                                    # its own release is old enough

    def test_a_release_is_as_old_in_any_time_zone_as_it_is_in_utc(self):
        # GitHub gives the publication time in UTC and its date was compared with the machine's own: ahead of UTC a
        # release counted as 14 days old up to 14 hours early, and behind UTC up to 12 hours late, so a laptop and CI
        # disagreed on the same release. At any moment one of these two zones is on another date than UTC.
        import time
        from datetime import datetime, timedelta, timezone

        def restore(value=os.environ.get("TZ")):
            os.environ.pop("TZ", None) if value is None else os.environ.update(TZ=value)
            time.tzset()
        self.addCleanup(restore)
        for zone in ("AHEAD-14", "BEHIND12"):                    # POSIX names: 14 hours ahead of UTC, 12 behind
            os.environ["TZ"] = zone
            time.tzset()
            utc_today = datetime.now(timezone.utc).date()
            for age, too_new in ((14, False), (13, True)):
                upstream = versions.Release("v4.3.2", utc_today - timedelta(days=age))
                rows = versions.report({"HELM_VERSION": "v4.3.1"}, fetch=lambda repo: upstream)
                with self.subTest(zone=zone, age=age):
                    self.assertEqual(rows[0].checked_on, utc_today)
                    self.assertEqual(rows[0].too_new, too_new)
                    self.assertEqual(versions.Row("HELM_VERSION", "helm/helm", "v4.3.1", "v4.3.2", "patch",
                                                  upstream.published).too_new, too_new)
            pinned = versions.report({"HELM_VERSION": "v4.3.2"},
                                     fetch=lambda repo: versions.Release("v4.3.2", utc_today - timedelta(days=14)))
            self.assertFalse(pinned[0].pinned_early, zone)        # 14 days old in UTC: not pinned early anywhere

    def test_a_release_without_a_date_is_never_held_back(self):
        rows = versions.report({"HELM_VERSION": "v4.3.0"}, fetch=lambda repo: "v4.3.1", today=date(2026, 10, 27))
        self.assertTrue(rows[0].behind)
        self.assertFalse(rows[0].too_new)


class PinFileTests(unittest.TestCase):
    def test_pins_read_as_the_scripts_that_source_the_file_read_them(self):
        # the scripts `. deploy/versions.env`; quotes, a trailing comment and a repeated pin read differently in
        # Python, and helm and gitops each had their own reader that kept the first value of a repeated pin
        import tempfile
        from unittest import mock

        from secure_mlops import gitops, helm
        text = ("# a comment\nHELM_VERSION=v4.3.0\nHELM_VERSION=\"v4.3.1\"\nREGISTRY='kind-registry:5000'   # zot on kind\n"
                "KIND_VERSION=v0.33.0 # checked 2026-12-19\nODD=a#b\n")
        with tempfile.TemporaryDirectory() as d:
            path = Path(d, "versions.env")
            path.write_text(text)
            self.assertEqual(versions.load_pins(path), {"HELM_VERSION": "v4.3.1", "REGISTRY": "kind-registry:5000",
                                                        "KIND_VERSION": "v0.33.0", "ODD": "a#b"})
            with mock.patch.object(versions, "VERSIONS", path):
                self.assertEqual(helm.pinned_version(), "v4.3.1")
                self.assertEqual(gitops.cluster_registry(), "kind-registry:5000")


class EarlierReleaseTests(unittest.TestCase):
    # uv on 12 Nov 2026: 0.13.7 (3 Nov) is too new, 0.13.6 (27 Oct) has been adoptable since 10 Nov
    UV = [versions.Release("0.13.7", date(2026, 11, 3)), versions.Release("0.13.6", date(2026, 10, 27)),
          versions.Release("0.13.5", date(2026, 10, 14))]
    DAY = date(2026, 11, 12)

    def test_the_newest_release_past_the_pin_that_is_old_enough(self):
        self.assertEqual(versions.newest_ready("0.13.5", self.UV, self.DAY), self.UV[1])
        self.assertEqual(versions.newest_ready("0.13.5", self.UV, date(2026, 11, 10)), self.UV[1])     # the day it turns 14 days old
        self.assertIsNone(versions.newest_ready("0.13.5", self.UV, date(2026, 11, 9)))
        self.assertIsNone(versions.newest_ready("0.13.6", self.UV, self.DAY))
        self.assertIsNone(versions.newest_ready("main", self.UV, self.DAY))
        self.assertIsNone(versions.newest_ready("0.13.5", [versions.Release("0.13.6")], self.DAY))

    def test_report_names_it_counts_it_and_looks_only_when_the_latest_is_too_new(self):
        seen = []
        def every(repo):
            seen.append(repo)
            return self.UV
        upstream = {"astral-sh/uv": self.UV[0], "helm/helm": versions.Release("v4.3.1", date(2026, 9, 1))}
        pins = {"UV_VERSION": "0.13.5", "HELM_VERSION": "v4.3.1"}
        rows = {r.component: r for r in versions.report(pins, fetch=upstream.get, today=self.DAY, fetch_all=every)}
        self.assertEqual(seen, ["astral-sh/uv"])                                         # helm is current: no second call
        self.assertEqual(rows["UV_VERSION"].ready, self.UV[1])
        self.assertTrue(rows["UV_VERSION"].too_new and rows["UV_VERSION"].adopt_now)
        text = versions.markdown(list(rows.values()))
        self.assertIn("| 0.13.5 | 0.13.7 | patch behind; published 2026-11-03, adoptable from 2026-11-17; "
                      "**0.13.6** (published 2026-10-27) is adoptable now |", text)
        self.assertIn("1 of 2 behind upstream\n", text)                                  # not counted as waiting
        data = {d["component"]: d for d in versions.as_json(list(rows.values()))}
        self.assertEqual((data["UV_VERSION"]["ready"], data["UV_VERSION"]["ready_published"], data["UV_VERSION"]["adopt_now"]),
                         ("0.13.6", "2026-10-27", True))
        # a caller with its own fetch and no fetch_all gets no lookup, so tests never reach the network
        rows = versions.report(pins, fetch=upstream.get, today=self.DAY)
        self.assertIsNone(rows[0].ready if rows[0].component == "UV_VERSION" else rows[1].ready)

    def test_the_stable_releases_come_highest_version_first(self):
        listing = [{"tag_name": "0.13.6", "published_at": "2026-10-27T08:00:00Z"},
                   {"tag_name": "0.13.7", "published_at": "2026-11-03T08:00:00Z"},
                   {"tag_name": "0.14.0", "published_at": "2026-11-04T08:00:00Z", "draft": True},
                   {"tag_name": "0.13.5", "published_at": "2026-10-14T08:00:00Z"}]
        def urlopen(request, timeout=None):
            return io.BytesIO(json.dumps(listing).encode())
        with mock.patch.object(versions.urllib.request, "urlopen", urlopen):
            self.assertEqual([r.tag for r in versions.github_stable("o/r")], ["0.13.7", "0.13.6", "0.13.5"])


class NodeImageTests(unittest.TestCase):
    NOTES = ("Images pre-built for this release:\n* v1.37.0: `kindest/node:v1.37.0@sha256:" + "a" * 64 + "`\n"
             "* v1.36.4: `kindest/node:v1.36.4@sha256:" + "b" * 64 + "`\n")

    def test_the_pinned_node_image_must_be_one_the_kind_release_lists(self):
        pins = {"KIND_VERSION": "v0.33.0", "KIND_NODE_IMAGE": "kindest/node:v1.37.0@sha256:" + "a" * 64}
        seen = []
        def body(repo, tag):
            seen.append((repo, tag)); return self.NOTES
        self.assertTrue(versions.node_image_listed(pins, body))
        self.assertEqual(seen, [("kubernetes-sigs/kind", "v0.33.0")])
        pins["KIND_NODE_IMAGE"] = "kindest/node:v1.37.0@sha256:" + "c" * 64      # same tag, another release's build
        self.assertFalse(versions.node_image_listed(pins, body))
        pins["KIND_NODE_IMAGE"] = "kindest/node:v1.37.0"                         # the tag alone pins nothing
        self.assertFalse(versions.node_image_listed(pins, body))

    def test_the_committed_node_image_is_pinned_by_digest(self):
        image = versions.load_pins(ROOT / "deploy/versions.env")["KIND_NODE_IMAGE"]
        self.assertRegex(image, r"^kindest/node:v\d+\.\d+\.\d+@sha256:[0-9a-f]{64}$")

    def test_the_committed_pins_pass_against_the_real_notes_shape(self):
        pins = versions.load_pins(ROOT / "deploy/versions.env")
        notes = f"* {pins['KIND_NODE_IMAGE'].split(':')[1].split('@')[0]}: `{pins['KIND_NODE_IMAGE']}`"
        self.assertTrue(versions.node_image_listed(pins, lambda repo, tag: notes))

    def test_json_carries_the_node_image_check_as_a_final_object(self):
        rows = versions.report({"HELM_VERSION": "v4.3.1"}, fetch=lambda repo: "v4.3.1")
        self.assertEqual(versions.as_json(rows, node_image_ok=False)[-1],
                         {"component": "KIND_NODE_IMAGE", "check": "listed in the pinned kind release's notes", "ok": False})
        self.assertEqual(len(versions.as_json(rows)), 1)

    def test_markdown_says_whether_the_node_image_is_listed(self):
        rows = versions.report({"HELM_VERSION": "v4.3.1"}, fetch=lambda repo: "v4.3.1")
        self.assertIn("Node image: listed, digest and all", versions.markdown(rows, node_image_ok=True))
        self.assertIn("**not among the images", versions.markdown(rows, node_image_ok=False))
        self.assertNotIn("Node image:", versions.markdown(rows))


class PinnedEarlyJsonTests(unittest.TestCase):
    def test_json_says_when_an_early_pin_was_published_and_becomes_adoptable(self):
        # the Markdown says "pinned early: published 2026-10-25, adoptable from 2026-11-08", but the JSON, which
        # leaves nothing derived implicit, said only pinned_early: true, so a tool could not tell when it clears
        upstream = [versions.Release("v4.3.2", date(2026, 10, 26)), versions.Release("v4.3.1", date(2026, 10, 25))]
        rows = versions.report({"HELM_VERSION": "v4.3.1"}, fetch=lambda repo: upstream[0], today=date(2026, 10, 27),
                               fetch_all=lambda repo: upstream)
        data = versions.as_json(rows)[0]
        self.assertTrue(data["pinned_early"])
        self.assertEqual((data["pinned_published"], data["pinned_adoptable_on"]), ("2026-10-25", "2026-11-08"))
        current = versions.as_json(versions.report({"HELM_VERSION": "v4.3.2"}, fetch=lambda repo: upstream[0],
                                                   today=date(2026, 10, 27)))[0]
        self.assertEqual((current["pinned_published"], current["pinned_adoptable_on"]), ("2026-10-26", "2026-11-09"))


class PinnedEarlyOnAnOlderLineTests(unittest.TestCase):
    def test_a_young_patch_of_an_older_line_is_early_though_the_latest_release_is_old(self):
        # the pinned release's date was looked up only when the latest was too new: v1.19.6, out two days ago, beside a
        # v1.20.1 from last month was reported as "minor behind" and pinned_early: false
        upstream = [versions.Release("v1.20.1", date(2026, 9, 20)), versions.Release("v1.19.6", date(2026, 10, 25)),
                    versions.Release("v1.19.5", date(2026, 9, 1))]
        def rows(pin):
            return versions.report({"KYVERNO_VERSION": pin}, fetch=lambda repo: upstream[0], today=date(2026, 10, 27),
                                   fetch_all=lambda repo: upstream)
        data = versions.as_json(rows("v1.19.6"))[0]
        self.assertEqual((data["pinned_early"], data["pinned_published"], data["pinned_adoptable_on"]),
                         (True, "2026-10-25", "2026-11-08"))
        self.assertEqual((data["adopt_now"], data["ready"]), (True, None))            # the latest itself can be taken
        text = versions.markdown(rows("v1.19.6"))
        self.assertIn("**pinned early**: published 2026-10-25, adoptable from 2026-11-08; **minor behind**", text)
        self.assertFalse(versions.as_json(rows("v1.19.5"))[0]["pinned_early"])


class MissingKindPinTests(unittest.TestCase):
    def test_a_pin_file_without_the_kind_pins_is_a_versions_error_not_a_key_error(self):
        # node_image_listed indexed the pins directly: a versions.env without KIND_NODE_IMAGE or KIND_VERSION ended
        # smlops versions in a KeyError traceback
        pins = {"KIND_VERSION": "v0.33.0", "KIND_NODE_IMAGE": "kindest/node:v1.37.0@sha256:" + "a" * 64}
        for missing in pins:
            partial = {k: v for k, v in pins.items() if k != missing}
            with self.subTest(missing=missing), \
                    self.assertRaisesRegex(versions.VersionsError, f"deploy/versions.env names no {missing}"):
                versions.node_image_listed(partial, lambda repo, tag: "")


class MalformedGithubAnswerTests(unittest.TestCase):
    def test_a_body_cut_short_or_of_the_wrong_shape_is_a_versions_error(self):
        # only OSError, ValueError and KeyError were turned into a VersionsError: a body cut short (IncompleteRead,
        # an http.client error), a listing of strings or a release list where the notes belong ended in a traceback
        import http.client

        class CutShort(FakeResponse):
            def read(self, *args):
                raise http.client.IncompleteRead(b'[{"tag_name": "v1.2', 400)

        with mock.patch.object(versions.urllib.request, "urlopen", lambda request, timeout=None: CutShort(None)):
            for lookup in (versions.github_latest, versions.github_stable):
                with self.subTest(lookup=lookup.__name__), self.assertRaisesRegex(versions.VersionsError, "o/r: "):
                    lookup("o/r")
            with self.assertRaisesRegex(versions.VersionsError, "o/r v1.2.3: could not read the release notes"):
                versions.github_release_body("o/r", "v1.2.3")
        for listing in (["v1.2.3"], [{"tag_name": "v1.2.3", "published_at": 20261020}]):
            urlopen, _ = serving({"/releases?per_page=50": listing})
            with self.subTest(listing=listing), mock.patch.object(versions.urllib.request, "urlopen", urlopen):
                with self.assertRaisesRegex(versions.VersionsError, "o/r: could not read the latest release"):
                    versions.github_latest("o/r")
                with self.assertRaisesRegex(versions.VersionsError, "o/r: could not read the releases"):
                    versions.github_stable("o/r")
        urlopen, _ = serving({"/releases/tags/v1.2.3": [{"body": "notes"}]})
        with mock.patch.object(versions.urllib.request, "urlopen", urlopen):
            with self.assertRaisesRegex(versions.VersionsError, "could not read the release notes"):
                versions.github_release_body("o/r", "v1.2.3")
