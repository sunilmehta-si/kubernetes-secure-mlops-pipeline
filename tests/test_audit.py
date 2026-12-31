import json
import unittest

from secure_mlops.audit import markdown, summarize


def event(kind, client, tickets, **extra):
    return json.dumps({"event": kind, "client": client, "tickets": tickets, **extra})


LINES = [event("predict", "support-tool", 2, digest="sha256:aa"),
         event("predict", "support-tool", 3, digest="sha256:aa"),
         event("predict", "chat-bot", 1, digest="sha256:bb"),
         event("feedback", "support-tool", 5, correct=4),
         event("feedback", "chat-bot", 1, correct=0),
         "2026-10-23T09:00:00Z INFO " + event("predict", "chat-bot", 1, digest="sha256:bb"),
         "uvicorn started", "", '{"event": "predict"}']


class AuditSummaryTests(unittest.TestCase):
    def test_tickets_and_confirmed_accuracy_per_client_and_requests_per_model(self):
        s = summarize(LINES)
        self.assertEqual(s["clients"]["support-tool"],
                         {"requests": 2, "tickets": 5, "confirmed": 5, "correct": 4, "refused": 0, "accuracy": 0.8})
        self.assertEqual(s["clients"]["chat-bot"]["accuracy"], 0.0)
        self.assertEqual(s["clients"]["chat-bot"]["requests"], 2)              # the prefixed line counts too
        self.assertEqual(s["models"], {"sha256:aa": 2, "sha256:bb": 2})
        self.assertEqual(s["skipped"], 2)                                      # not JSON, and incomplete

    def test_markdown_tables(self):
        text = markdown(summarize(LINES))
        self.assertIn("| support-tool | 2 | 5 | 5 | 4 (80.0%) |", text)
        self.assertIn("| `sha256:aa` | 2 |", text)
        self.assertIn("2 line(s) were not audit events", text)
        self.assertIn("| nobody | 0 | 0 | 0 | - | 0 |", markdown({"clients": {"nobody": {
            "requests": 0, "tickets": 0, "confirmed": 0, "correct": 0, "refused": 0, "accuracy": None}}, "models": {}, "skipped": 0}))

    def test_feedback_with_an_impossible_correct_count_is_skipped_not_a_crash(self):
        lines = [event("feedback", "a", 2, correct=2),
                 event("feedback", "a", 2, correct="two"), event("feedback", "a", 2, correct=None),
                 event("feedback", "a", 2, correct=5), event("feedback", "a", 2, correct=-1),
                 event("feedback", "a", -3, correct=0), event("predict", "a", 2.5, digest="sha256:aa")]
        s = summarize(lines)
        self.assertEqual(s["clients"]["a"], {"requests": 0, "tickets": 0, "confirmed": 2, "correct": 2, "refused": 0, "accuracy": 1.0})
        self.assertEqual(s["skipped"], 6)

    def test_refused_requests_are_counted_per_client_and_not_called_foreign_lines(self):
        # the server names the client of a refused request in a line of its own, without a ticket count
        refused = [json.dumps({"event": "refused", "request": "predict", "status": 429, "client": "chat-bot"}),
                   json.dumps({"event": "refused", "request": "feedback", "status": 403, "client": "new-bot"})]
        s = summarize([event("predict", "chat-bot", 1, digest="sha256:bb"), *refused])
        self.assertEqual({c: n["refused"] for c, n in s["clients"].items()}, {"chat-bot": 1, "new-bot": 1})
        self.assertEqual((s["clients"]["chat-bot"]["requests"], s["models"], s["skipped"]), (1, {"sha256:bb": 1}, 0))
        self.assertIn("| chat-bot | 1 | 1 | 0 | - | 1 |", markdown(s))
        self.assertNotIn("were skipped", markdown(s))

    def test_a_line_nested_too_deeply_is_skipped_not_a_crash(self):
        # json raises RecursionError for it, which is no ValueError: one such line lost the whole summary
        deep = '{"event": "predict", "client": "a", "tickets": 1, "extra": ' + "[" * 200_000 + "]" * 200_000 + "}"
        s = summarize([deep, event("predict", "a", 2, digest="sha256:aa")])
        self.assertEqual((s["clients"]["a"]["tickets"], s["skipped"]), (2, 1))


class MissingCorrectTests(unittest.TestCase):
    def test_feedback_without_a_correct_count_is_skipped_not_counted_as_all_wrong(self):
        # the server writes `correct` on every feedback line; one without it was read as 0 correct, so a cut or
        # hand-made line lowered the client's confirmed accuracy instead of being skipped
        s = summarize([event("feedback", "a", 4, correct=4), event("feedback", "a", 4)])
        self.assertEqual(s["clients"]["a"], {"requests": 0, "tickets": 0, "confirmed": 4, "correct": 4, "refused": 0, "accuracy": 1.0})
        self.assertEqual(s["skipped"], 1)


if __name__ == "__main__":
    unittest.main()
