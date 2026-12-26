import unittest

import pandas as pd

from secure_mlops.data import DataSpec, generate
from secure_mlops.validate import validate


def frame(n=600, **spec):
    return pd.DataFrame(generate(DataSpec(n=n, **spec)))


class ValidateTests(unittest.TestCase):
    def test_generated_tickets_pass(self):
        r = validate(frame())
        self.assertTrue(r.ok, r.problems)
        self.assertEqual(r.rows, 600)

    def test_row_problems_are_all_reported_at_once(self):
        f = frame()
        f.loc[0, "channel"] = "fax"
        f.loc[1, "label"] = "sales"
        f.loc[2, "text"] = "hi"
        problems = validate(f).problems
        self.assertEqual(len(problems), 3, problems)
        self.assertTrue(any("channel" in p and "'fax'" in p for p in problems))
        self.assertTrue(any(p.startswith("label") for p in problems))
        self.assertTrue(any(p.startswith("text") for p in problems))

    def test_unexpected_or_missing_columns_fail(self):
        self.assertFalse(validate(frame().assign(extra=1)).ok)
        self.assertFalse(validate(frame().drop(columns=["tier"])).ok)

    def test_dataset_checks(self):
        f = frame()
        lopsided = pd.concat([f[f["label"] != "security"], f[f["label"] == "security"].head(5)])
        self.assertIn("only 5 'security' tickets", " ".join(validate(lopsided).problems))
        dup = pd.concat([f] + [f.assign(ticket_id=f["ticket_id"] + f"-{k}") for k in range(2)])
        self.assertIn("duplicate another ticket", " ".join(validate(dup).problems))

    def test_text_that_is_only_whitespace_is_not_a_ticket(self):
        f = frame()
        f.loc[0, "text"] = "        "
        f.loc[1, "text"] = "   ok   "
        f.loc[2, "ticket_id"] = "  "
        problems = validate(f).problems
        self.assertEqual(len(problems), 2, problems)
        self.assertTrue(any(p.startswith("text:") and "2 row(s)" in p for p in problems), problems)
        self.assertTrue(any(p.startswith("ticket_id:") for p in problems), problems)


class PersonalDataTests(unittest.TestCase):
    def test_personal_data_fails_the_contract_with_masked_examples(self):
        f = frame()
        f.loc[3, "text"] += " email me at jane.doe@example.com"
        f.loc[4, "text"] += " my card 4111 1111 1111 1111 was charged"
        problems = validate(f).problems
        self.assertEqual(len(problems), 1, problems)
        self.assertIn("2 ticket(s) contain personal data (email: 1, payment card: 1)", problems[0])
        self.assertNotIn("jane.doe", problems[0])
        self.assertNotIn("4111 1111", problems[0])

    def test_a_bad_row_does_not_hide_personal_data_or_dataset_problems(self):
        f = frame()
        f.loc[0, "channel"] = "fax"
        f.loc[3, "text"] += " email me at jane.doe@example.com"
        lopsided = pd.concat([f[f["label"] != "security"], f[f["label"] == "security"].head(5)])
        problems = validate(lopsided).problems
        self.assertEqual(len(problems), 3, problems)
        self.assertTrue(any(p.startswith("channel") for p in problems), problems)
        self.assertTrue(any("contain personal data (email: 1)" in p for p in problems), problems)
        self.assertTrue(any("only 5 'security' tickets" in p for p in problems), problems)
        missing = validate(f.drop(columns=["label"])).problems              # checks that need no label still run
        self.assertTrue(any("personal data" in p for p in missing), missing)

    def test_a_rejected_ticket_is_not_copied_into_the_report(self):
        f = frame()
        f.loc[0, "text"] = "please refund me, write to jane.doe@example.com " + "x" * 2000
        problems = validate(f).problems
        self.assertEqual(len(problems), 2, problems)
        self.assertTrue(any(p.startswith("text: str_length") and "2048 characters" in p for p in problems), problems)
        self.assertFalse(any("jane.doe" in p or "refund me" in p for p in problems), problems)

    def test_copies_that_differ_only_in_case_or_punctuation_are_duplicates(self):
        # the same ticket to the model, so the same ticket to the duplicate limit, as the leakage measure counts it
        f = frame()
        copies = [f.assign(ticket_id=f["ticket_id"] + "-upper", text=f["text"].str.upper()),
                  f.assign(ticket_id=f["ticket_id"] + "-bang", text=f["text"] + "!")]
        problems = validate(pd.concat([f, *copies], ignore_index=True)).problems
        self.assertTrue(any("duplicate another ticket" in p for p in problems), problems)

    def test_personal_data_in_another_column_is_found_and_never_quoted(self):
        # tickets keyed by the customer's email kept it in every training file, unchecked; and a row problem quoted
        # the bad value as it was, so a duplicated email id or a phone number shifted into channel was copied out
        f = frame()
        f.loc[0, "ticket_id"] = "jane.doe@example.com"
        f.loc[1, "ticket_id"] = "jane.doe@example.com"
        f.loc[2, "channel"] = "call 07700 900123"
        problems = validate(f).problems
        self.assertTrue(any(p.startswith("ticket_id: 2 ticket(s) contain personal data (email: 2)") for p in problems),
                        problems)
        self.assertTrue(any(p.startswith("ticket_id: field_uniqueness") for p in problems), problems)
        self.assertTrue(any(p.startswith("channel: isin") for p in problems), problems)
        for p in problems:
            self.assertNotIn("jane.doe", p)
            self.assertNotIn("900123", p)
        # numeric ids pass the card checksum one time in ten: only an email address in an id is personal data
        self.assertTrue(validate(frame(seed=1234567)).ok)

    def test_a_file_of_a_header_and_no_tickets_is_reported_not_a_crash(self):
        # the count of email ids summed a text column: over no rows pandas answers '' and int('') raised, so an export
        # with its header and nothing else was a traceback in data validate, not "only 0 'billing' tickets"
        import io
        f = pd.read_csv(io.StringIO("ticket_id,text,channel,tier,label\n"), dtype=str, keep_default_na=False)
        report = validate(f)
        self.assertEqual(report.rows, 0)
        self.assertIn("label: only 0 'billing' tickets (need 20)", report.problems)
        self.assertFalse(any("personal data" in p or "duplicate" in p for p in report.problems), report.problems)
