import datetime as dt
import tempfile
import time
import unittest
from pathlib import Path

import yaml

from secure_mlops.risk import RiskError, load, parse

ROOT = Path(__file__).resolve().parents[1]
ENTRY = yaml.safe_load((ROOT / "configs/models/ticket-router.yaml").read_text())


class RiskTests(unittest.TestCase):
    def test_committed_entry_is_valid(self):
        e = load("ticket-router", ROOT / "configs/models")
        self.assertEqual((e.risk_tier, e.human_in_the_loop), ("minimal", True))

    def test_missing_unknown_and_bad_values_are_errors(self):
        for change, message in (({"owner": ""}, "missing owner"), ({"extra": 1}, "unknown extra"),
                                ({"risk_tier": "low"}, "risk_tier must be"),
                                ({"risk_tier": "high", "human_in_the_loop": False}, "human in the loop"),
                                ({"review_by": dt.date(2020, 1, 1)}, "review_by after reviewed")):
            with self.subTest(change=change), self.assertRaisesRegex(RiskError, message):
                parse({**ENTRY, **change})

    def test_overdue_review_and_missing_entry_block_promotion(self):
        e = parse(ENTRY)
        e.check_current(e.review_by)
        with self.assertRaisesRegex(RiskError, "review was due"):
            e.check_current(e.review_by + dt.timedelta(days=1))
        with tempfile.TemporaryDirectory() as d, self.assertRaisesRegex(RiskError, "no risk register entry"):
            load("other-model", d)

    def test_today_is_the_utc_date_whatever_the_machine_s_time_zone(self):
        # registry.retire and the version report date by UTC; the register took the machine's own date, so the same
        # entry was overdue on one machine and current on another
        from unittest import mock
        now = dt.datetime.now(dt.timezone.utc)
        other_day = "UTC-14" if now.hour >= 10 else "UTC+12"                # POSIX signs: a zone where it is another day
        self.addCleanup(time.tzset)                                     # once the patch below is undone
        with mock.patch.dict("os.environ", {"TZ": other_day}):
            time.tzset()
            self.assertNotEqual(dt.date.today(), now.date())
            entry = {**ENTRY, "reviewed": now.date() - dt.timedelta(days=30)}
            parse({**entry, "review_by": now.date()}).check_current()
            with self.assertRaisesRegex(RiskError, "review was due"):
                parse({**entry, "review_by": now.date() - dt.timedelta(days=1)}).check_current()

    def test_a_retired_model_is_never_trained_or_promoted_again(self):
        e = parse({**ENTRY, "retired": dt.date(2026, 11, 1), "retired_reason": "replaced by a vendor router"})
        e.check_current(dt.date(2026, 10, 31))                          # still live the day before
        with self.assertRaisesRegex(RiskError, "retired on 2026-11-01 \\(replaced by a vendor router\\)"):
            e.check_current(dt.date(2026, 11, 1))
        for change in ({"retired": dt.date(2026, 11, 1)}, {"retired_reason": "why"},
                       {"retired": "soon", "retired_reason": "why"}):
            with self.subTest(change=change), self.assertRaisesRegex(RiskError, "retired"):
                parse({**ENTRY, **change})

    def test_a_date_with_a_time_of_day_is_refused_not_a_crash_later(self):
        entry = yaml.safe_load(yaml.safe_dump(ENTRY).replace("review_by: 2027-04-18", "review_by: 2027-04-18 12:00:00"))
        self.assertIsInstance(entry["review_by"], dt.datetime)                 # what YAML makes of it
        with self.assertRaisesRegex(RiskError, "must be dates"):
            parse(entry)
        with self.assertRaisesRegex(RiskError, "retired must be a date"):
            parse({**ENTRY, "retired": dt.datetime(2026, 11, 1, 9, 0), "retired_reason": "replaced"})

    def test_out_of_scope_must_be_a_list_of_uses_not_one_string(self):
        with self.assertRaisesRegex(RiskError, "out_of_scope must be a list"):
            parse({**ENTRY, "out_of_scope": "Deciding refunds"})
        with self.assertRaisesRegex(RiskError, "out_of_scope must be a list"):
            parse({**ENTRY, "out_of_scope": ["Deciding refunds", {"use": "x"}]})
        self.assertEqual(parse(ENTRY).out_of_scope, tuple(ENTRY["out_of_scope"]))

    def test_human_in_the_loop_must_be_true_or_false_not_a_word(self):
        for value in ("no", "false", "yes", 1):
            with self.subTest(value=value), self.assertRaisesRegex(RiskError, "human_in_the_loop must be true or false"):
                parse({**ENTRY, "human_in_the_loop": value})
        self.assertFalse(parse({**ENTRY, "human_in_the_loop": False}).human_in_the_loop)

    def test_an_entry_that_sets_a_field_twice_or_is_not_yaml_is_refused(self):
        text = (ROOT / "configs/models/ticket-router.yaml").read_text()
        with tempfile.TemporaryDirectory() as d:
            # a reviewer reads risk_tier: high and the gate acts on the later risk_tier: minimal
            (Path(d) / "ticket-router.yaml").write_text(text.replace("risk_tier: minimal", "risk_tier: high") +
                                                       "risk_tier: minimal\n")
            with self.assertRaisesRegex(RiskError, "risk_tier is set twice; keep one"):
                load("ticket-router", d)
            (Path(d) / "ticket-router.yaml").write_text(text + "out_of_scope: [\n")
            with self.assertRaisesRegex(RiskError, "not valid YAML"):
                load("ticket-router", d)

    def test_a_field_name_that_is_not_text_is_named_not_a_crash(self):
        for extra in ({1: "x"}, {True: "x", "ownr": "y"}, {None: "x"}):
            with self.subTest(extra=extra), self.assertRaisesRegex(RiskError, "unknown"):
                parse({**ENTRY, **extra})

    def test_text_fields_must_be_text_not_numbers_lists_or_blanks(self):
        # intended_use is written into the model card, which would crash on a number after the gate had passed, and
        # a blank one would leave the card with no intended use at all
        for field in ("name", "owner", "intended_use", "affected_people"):
            for value in (42, ["support"], "   "):
                with self.subTest(field=field, value=value), self.assertRaisesRegex(RiskError, field):
                    parse({**ENTRY, field: value})

    def test_a_model_name_cannot_reach_an_entry_outside_the_register(self):
        # the register is configs/models, reviewed by its code owners: "../elsewhere/x" must not read an entry from an
        # unreviewed directory, even one whose name field matches
        with tempfile.TemporaryDirectory() as d:
            register, elsewhere = Path(d, "models"), Path(d, "elsewhere")
            register.mkdir(), elsewhere.mkdir()
            name = "../elsewhere/x"
            (elsewhere / "x.yaml").write_text(yaml.safe_dump({**ENTRY, "name": name}))
            with self.assertRaisesRegex(RiskError, "not a model name"):
                load(name, register)
            for bad in ("", ".", "..", "a/b", "a\\b"):
                with self.subTest(name=bad), self.assertRaisesRegex(RiskError, "not a model name"):
                    load(bad, register)

    def test_an_empty_register_setting_is_unset_not_the_working_directory(self):
        # SMLOPS_RISK_DIR="" (a deploy value that came back empty) made the register Path(""), the working directory,
        # so gate G0 read whatever entry sat there; every other SMLOPS_ setting treats empty as unset
        import os
        from unittest import mock

        from secure_mlops.risk import register_dir
        for value in ("", "  "):
            with self.subTest(value=value), mock.patch.dict(os.environ, {"SMLOPS_RISK_DIR": value}):
                self.assertEqual(register_dir(), Path("configs/models"))
        with mock.patch.dict(os.environ, {"SMLOPS_RISK_DIR": "/app/configs/models"}):
            self.assertEqual(register_dir(), Path("/app/configs/models"))

    def test_an_entry_that_is_not_utf8_is_a_risk_error_naming_the_file(self):
        # an owner or a use typed with an accent in a Windows editor: the run stopped on the codec's reason alone,
        # with nothing to say it was the risk entry, a file the command line never names
        with tempfile.TemporaryDirectory() as d:
            text = yaml.safe_dump({**ENTRY, "owner": "José"}, allow_unicode=True)
            Path(d, "ticket-router.yaml").write_bytes(text.encode("latin-1"))
            with self.assertRaisesRegex(RiskError, r"ticket-router\.yaml: not UTF-8 text \(byte \d+\)"):
                load("ticket-router", d)
            Path(d, "ticket-router.yaml").write_text(text, encoding="utf-8")
            self.assertEqual(load("ticket-router", d).owner, "José")
