import unittest

from secure_mlops.data import DataSpec, generate
from secure_mlops.pii import scan, summary


class PiiTests(unittest.TestCase):
    def test_finds_and_masks_common_identifiers(self):
        text = ("please call me on +91 98290 12345 or (415) 555-0134, mail jane.doe@example.com, "
                "card 4111 1111 1111 1111, IBAN GB82 WEST 1234 5698 7654 32")
        kinds = sorted(f.kind for f in scan(text))
        self.assertEqual(kinds, ["IBAN", "email", "payment card", "phone", "phone"])
        for f in scan(text):
            self.assertIn("***", f.masked)
            self.assertNotIn("98290 12345", f.masked)
            self.assertNotIn("jane.doe", f.masked)

    def test_identifiers_as_people_type_them(self):
        for text, kind in (("my iban is gb82 west 1234 5698 7654 32", "IBAN"),
                           ("IBAN de89370400440532013000 for the refund", "IBAN"),
                           ("call me on +44 (0)20 7946 0958 after 5", "phone"),
                           ("whatsapp +49 (0) 30 901820", "phone")):
            with self.subTest(text=text):
                self.assertEqual([f.kind for f in scan(text)], [kind])
        self.assertEqual(scan("the ticket ab12 cdef ghij klmn is open"), [])      # IBAN-shaped, fails mod 97

    def test_checksums_keep_ordinary_numbers_out(self):
        for text in ("order #12345 ref 482913", "error E404 at 5pm", "case 123456789012", "4111 1111 1111 1112",
                     "invoice $229 for order #99999", "GB82 WEST 1234 5698 7654 33"):
            with self.subTest(text=text):
                self.assertEqual(scan(text), [])

    def test_synthetic_tickets_contain_no_personal_data(self):
        rows, kinds, _ = summary(r["text"] for r in generate(DataSpec(n=10000, drift=0.5)))
        self.assertEqual((rows, dict(kinds)), (0, {}))

    def test_names_where_tickets_carry_them_are_found_and_masked(self):
        for text, name in (("Hi, my name is Priya Shah and my order is late", "Priya Shah"),
                           ("this is Tom, the login keeps failing", "Tom"),
                           ("Dear Ms Okafor, the refund never came", "Okafor"),
                           ("parcel lost. Regards, Jan de Vries", "Jan de Vries"),
                           ("thanks, Sean O'Brien", "Sean O'Brien"),
                           ("I'm Jean-Luc Picard and I was charged twice", "Jean-Luc Picard")):
            with self.subTest(text=text):
                (finding,) = scan(text)
                self.assertEqual(finding.kind, "name")
                self.assertTrue(finding.masked.startswith(name[0]) and finding.masked.endswith(name[-1]))
                self.assertNotIn(name, finding.masked)

    def test_a_name_on_the_line_under_a_sign_off_is_found_without_a_comma(self):
        # most mail programs' signatures: the sign-off was only read with a comma after it, and "best wishes" and
        # "yours faithfully" not at all, so the same letter passed or failed by its punctuation
        for text, name in (("The parcel is lost.\nBest regards\nPriya Shah", "Priya Shah"),
                           ("Please help\nKind regards\n\nJan de Vries\n12 High St", "Jan de Vries"),
                           ("It broke again.\r\nThanks\r\nTom\r\n", "Tom"), ("bye\nCheers!\nZoë", "Zoë"),
                           ("Yours faithfully, Tom Baker", "Tom Baker"), ("Best wishes,\nPriya", "Priya"),
                           ("Many thanks\nRegards\nTom", "Tom"), ("It is broken. Thanks\nTom", "Tom"),
                           ("Thanks, regards\nTom", "Tom"), ("Thanks,\nKind regards\nTom", "Tom")):
            with self.subTest(text=text):
                (finding,) = scan(text)
                self.assertEqual(finding.kind, "name")
                self.assertTrue(finding.masked.startswith(name[0]) and finding.masked.endswith(name[-1]))
        for text in ("Thanks\nSupport Team", "Many thanks\nThe app works now", "My regards\nto the team",
                     "Thanks\nIt works", "I want the best\nPremium plan", "thanks\nOrder 1234",
                     "Thanks\nRegards", "Best\nRegards", "Thanks,\nYours Sincerely", "Thanks\nHello"):
            with self.subTest(text=text):
                self.assertEqual(scan(text), [])

    def test_cue_words_without_a_person_are_not_names(self):
        for text in ("this is Urgent, the app crashes", "Thanks, Support Team", "Hi All, the site is down",
                     "I am Unable to log in", "this is the third time", "Hello there", "Regards, Billing",
                     "I am not getting emails", "Thanks for the help"):
            with self.subTest(text=text):
                self.assertEqual(scan(text), [])

    def test_a_card_next_to_another_number_is_still_found(self):
        for text in ("card 4111 1111 1111 1111 09/27 please refund", "card 4111 1111 1111 1111 123 thanks",
                     "ref 12 4111-1111-1111-1111 was charged twice"):
            with self.subTest(text=text):
                self.assertEqual([(f.kind, f.masked) for f in scan(text)], [("payment card", "41************11")])

    def test_an_iban_followed_by_a_short_word_is_still_found(self):
        for text, masked in (("IBAN BE68 5390 0754 7034 for the refund", "BE************34"),
                             ("ES91 2100 0418 4502 0005 1332 is my account", "ES********************32"),
                             ("send it to BE68539007547034 ok", "BE************34")):
            with self.subTest(text=text):
                self.assertEqual([(f.kind, f.masked) for f in scan(text)], [("IBAN", masked)])

    def test_phone_numbers_in_national_formats(self):
        for text, masked in (("call me on (415)555-0134 today", "41******34"),
                             ("my number is 020 7946 0958", "02*******58"),
                             ("text 07700 900123 after 5", "07*******23"),
                             ("ring 098290 12345 please", "09*******45")):
            with self.subTest(text=text):
                self.assertEqual([(f.kind, f.masked) for f in scan(text)], [("phone", masked)])
        for text in ("on 01 12 2026 at 10", "ref 0123 4567", "error 0 404 500"):
            with self.subTest(text=text):
                self.assertEqual(scan(text), [])
        self.assertEqual([f.kind for f in scan("IBAN GB48 WEST 1234 0123 4567 89")], ["IBAN"])
        self.assertEqual([f.kind for f in scan("amex 3782 000002 10005 ok")], ["payment card"])

    def test_a_national_number_written_in_pairs_is_a_phone(self):
        # French numbers are five pairs, and only four groups after the trunk 0 were not looked for: all three passed
        for text in ("appelez le 06 12 34 56 78 svp", "tel 01.23.45.67.89", "mobile 07-12-34-56-78"):
            with self.subTest(text=text):
                self.assertEqual([f.kind for f in scan(text)], ["phone"])
        for text in ("on 05.11.26 14.30 it failed", "steps 01 02 03 04", "row 01 22 33 44 55 66", "at 05.11.2026 10.22"):
            with self.subTest(text=text):
                self.assertEqual(scan(text), [])

    def test_a_date_with_a_time_after_it_is_not_a_phone(self):
        # the day's 0 read as a trunk 0, and the date with the hour after it has a phone's ten digits: one such
        # ticket failed the data contract as personal data
        for text in ("failed on 01-02-2026 10:22 again", "down since 05.11.2026 14:30", "05 11 2026 14:30:22 crash",
                     "charged 09-30-2026 08:15", "05-11-2026 14.30"):
            with self.subTest(text=text):
                self.assertEqual(scan(text), [])
        for text in ("ring 01 2220 3456", "01274 20 26 10", "on 05.11.2026 020 7946 0958 rang"):
            with self.subTest(text=text):                               # still phones, and a phone after a date
                self.assertEqual([f.kind for f in scan(text)], ["phone"])

    def test_a_greeting_typed_in_lower_case_still_names_the_person(self):
        for text, name in (("hi Priya, the app crashes on login", "Priya"), ("hello Sam my parcel is late", "Sam"),
                           ("dear Mr Okafor, the refund never came", "Okafor")):
            with self.subTest(text=text):
                self.assertEqual([(f.kind, f.masked) for f in scan(text)], [("name", name[0] + "*" * max(3, len(name) - 2) + name[-1])])
        self.assertEqual(scan("hi team, hi All, hello there"), [])

    def test_a_surname_with_an_apostrophe_is_found_whole_with_either_apostrophe(self):
        # O'Brien is one surname, not "O" left behind; phones turn ' into ’, and "I’m" is still a self-introduction
        for text, name in (("thanks, Sean O'Brien", "Sean O'Brien"), ("thanks, Sean O’Brien", "Sean O’Brien"),
                           ("Regards, Mary D'Angelo", "Mary D'Angelo"), ("Dear Mr O'Brien,", "O'Brien"),
                           ("I’m Priya Shah and my invoice is wrong", "Priya Shah")):
            with self.subTest(text=text):
                (finding,) = scan(text)
                self.assertEqual(finding.kind, "name")
                self.assertEqual(len(finding.masked), len(name.replace(" ", "")))      # the whole name, not "Sean O"

    def test_a_name_after_a_greeting_and_a_comma_is_found(self):
        # "Hi, Priya" is how most chat tickets open; the comma after the greeting hid the name
        for text, name in (("Hi, Priya the app crashes on login", "Priya"), ("Hello, Tom Brown here", "Tom Brown"),
                           ("Dear, Ms Okafor the refund never came", "Okafor"), ("hi,Sam my parcel is late", "Sam")):
            with self.subTest(text=text):
                self.assertEqual([(f.kind, f.masked) for f in scan(text)],
                                 [("name", name[0] + "*" * max(3, len(name.replace(" ", "")) - 2) + name[-1])])
        for text in ("Hi, Team the site is down", "Hello, Can you help", "Hi, Please refund me", "Hi, I need help",
                     "Hello, Thanks for the reply", "Hi, Good morning"):
            with self.subTest(text=text):
                self.assertEqual(scan(text), [])

    def test_a_name_with_an_accented_letter_is_found_whole(self):
        # the name pattern took only A to Z: Élodie and Łukasz were missed, and Zoë was cut to "Zo"
        for text, name in (("my name is Élodie Durand", "Élodie Durand"), ("Regards, Łukasz Nowak", "Łukasz Nowak"),
                           ("Dear Ms Núñez, the refund never came", "Núñez"), ("Hi Øyvind the app crashes", "Øyvind"),
                           ("I'm Zoë Ångström and I was charged twice", "Zoë Ångström")):
            with self.subTest(text=text):
                letters = name.replace(" ", "")
                self.assertEqual([(f.kind, f.masked) for f in scan(text)],
                                 [("name", letters[0] + "*" * max(3, len(letters) - 2) + letters[-1])])

    def test_an_international_number_dialled_with_00_is_a_phone(self):
        # Europe and India dial abroad with 00, not +: "0044 20 7946 0958" was too long for a national number and
        # had no + to be an international one, so it was missed
        for text, masked in (("call me on 0044 20 7946 0958", "00**********58"),
                             ("my number is 0091 98765 43210", "00**********10"),
                             ("ring 001 415 555 0134 after 5", "00*********34")):
            with self.subTest(text=text):
                self.assertEqual([(f.kind, f.masked) for f in scan(text)], [("phone", masked)])
        for text in ("ref 0012345678 is open", "order 00012345 shipped", "error 0044 again"):
            with self.subTest(text=text):
                self.assertEqual(scan(text), [])

    def test_a_name_given_as_my_names_or_in_a_name_field_is_found(self):
        # "my name's Priya Shah" and a web form's "Name: Priya Shah" line are self-introductions too, and were missed
        for text, name in (("my name's Priya Shah and my order is late", "Priya Shah"),
                           ("My name’s Tom, the login keeps failing", "Tom"),
                           ("My name is: Jan de Vries", "Jan de Vries"),
                           ("Name: Priya Shah\nOrder never arrived", "Priya Shah"),
                           ("order late\nFull name: Tom Brown", "Tom Brown")):
            with self.subTest(text=text):
                letters = name.replace(" ", "")
                self.assertEqual([(f.kind, f.masked) for f in scan(text)],
                                 [("name", letters[0] + "*" * max(3, len(letters) - 2) + letters[-1])])
        for text in ("Product name: Atlas router keeps dropping", "the file name: Report is wrong",
                     "Name: Support Team"):
            with self.subTest(text=text):
                self.assertEqual(scan(text), [])

    def test_an_email_address_with_an_accented_letter_is_found_whole(self):
        # the pattern took only A to Z: josé@example.com and an internationalised domain were missed outright
        for text, address in (("write to josé@example.com today", "josé@example.com"),
                              ("mail priya@exämple.de please", "priya@exämple.de"),
                              ("reply to zoë.ångström@post.se", "zoë.ångström@post.se")):
            with self.subTest(text=text):
                self.assertEqual([(f.kind, f.masked) for f in scan(text)],
                                 [("email", address[0] + "*" * (len(address) - 2) + address[-1])])
        self.assertEqual(scan("ping @support or me@ later"), [])

    def test_a_letter_that_only_looks_latin_in_an_iban_shaped_run_is_not_a_crash(self):
        # with case ignored [A-Z] also takes the Turkish "İ" and the Kelvin sign "K", which are no base-36 digits:
        # the mod-97 check raised ValueError and the scan of the whole split stopped on that one ticket
        for text in ("hesap İB12 3456 7890 1234 kapalı", "ref AB12 345\u212a 6789 please", "sipariş Tİ12 3456 7890"):
            with self.subTest(text=text):
                self.assertEqual(scan(text), [])
        self.assertEqual([(f.kind, f.masked) for f in scan("İade için TR33 0006 1005 1978 6457 8413 26 lütfen")],
                         [("IBAN", "TR**********************26")])

    def test_a_number_set_with_no_break_spaces_or_typographic_dashes_is_found(self):
        # a web page, a PDF or a banking app keeps a number on one line with no-break or thin spaces, non-breaking
        # hyphens or en dashes between its groups. The card and IBAN patterns took only the plain space and hyphen,
        # and the phone pattern only the plain hyphen, so a number pasted from one of them passed the gate unseen.
        card, iban, phone = ("payment card", "41************11"), ("IBAN", "GB******************32"), ("phone", "41******34")
        for text, found in (("card 4111\u00a01111\u00a01111\u00a01111 was charged twice", card),
                            ("card 4111\u202f1111\u202f1111\u202f1111", card), ("card 4111\u20091111\u20091111\u20091111", card),
                            ("card 4111\u20111111\u20111111\u20111111", card), ("card 4111\u20131111\u20131111\u20131111", card),
                            ("IBAN GB82\u00a0WEST\u00a01234\u00a05698\u00a07654\u00a032 for the refund", iban),
                            ("call (415)\u00a0555\u20110134 today", phone), ("call 415\u2013555\u20130134 today", phone)):
            with self.subTest(text=text):
                self.assertEqual([(f.kind, f.masked) for f in scan(text)], [found])
        self.assertEqual([(f.kind, f.masked) for f in scan("Regards, Priya\u00a0Shah")], [("name", "P*******h")])
        for text in ("invoices 41111111 \u2013 11111111 are open", "open 0900\u20131700, closed 1200\u20131300",
                     "pages 4111\u00a0\u00a01111\u00a0\u00a01111\u00a0\u00a01111"):
            with self.subTest(text=text):
                self.assertEqual(scan(text), [])

    def test_a_long_run_of_numbers_is_searched_for_a_card_in_seconds_not_minutes(self):
        # every stretch of digit groups in a run was joined before its length was looked at: the work grew with the
        # cube of the groups, so one ticket with a pasted column of 5,000 numbers held the scan for over a minute
        # (68 s here) and one of 20,000 for most of an hour. Only stretches of 13 to 19 digits can be a card.
        import time
        started = time.perf_counter()
        self.assertEqual([(f.kind, f.masked) for f in scan("7 " * 5000 + "and the card 4111 1111 1111 1111")],
                         [("payment card", "41************11")])
        self.assertLess(time.perf_counter() - started, 5)
        # the longest stretch that is a card still wins, and the first of two as long
        self.assertEqual(scan("4111 1111 1111 1111 0")[0].masked, "41************11")
        self.assertEqual(scan("0 4111 1111 1111 1111 0")[0].masked, "04*************11")
        self.assertEqual(scan("5500 0000 0000 0004 4111 1111 1111 1111")[0].masked, "55************04")

    def test_a_national_number_with_its_area_code_in_brackets_is_a_phone(self):
        # "(020) 7946 0958" is how a British or German number is written as often as not; brackets were known only
        # around three digits followed by 3-4 (the North American form), so these were missed
        for text, masked in (("call me on (020) 7946 0958 after 5", "02*******58"),
                             ("my number is (0161) 496 0123", "01*******23"),
                             ("ring (089)2345 6789 please", "08*******89"),
                             ("fax (01632) 960-123", "01*******23")):
            with self.subTest(text=text):
                self.assertEqual([(f.kind, f.masked) for f in scan(text)], [("phone", masked)])
        for text in ("delivered (01 12 2026) at 10", "error (0) 404 500", "see section (012) 34", "ref (0123) 4567"):
            with self.subTest(text=text):
                self.assertEqual(scan(text), [])

    def test_a_two_letter_name_is_not_printed_whole_between_the_stars(self):
        # a name keeps its first and last letter in a report; for Jo, Li or Ed that is the whole name, so "J***o" was
        # the copy of personal data the report promises not to be
        for text, name in (("Regards, Jo", "Jo"), ("hi Li, the app crashes on login", "Li"), ("this is Ed", "Ed")):
            with self.subTest(text=text):
                (finding,) = scan(text)
                self.assertEqual((finding.kind, finding.masked), ("name", "***"))
        self.assertEqual(summary(["Regards, Jo"]), (1, {"name": 1}, ["name ***"]))
        self.assertEqual([f.masked for f in scan("Regards, Tom")], ["T***m"])        # a letter is hidden: as before

    def test_an_international_number_with_its_area_code_in_brackets_is_a_phone(self):
        # after the country code only the trunk "(0)" was allowed in brackets: "+49 (30) 901820", which is how most
        # signatures and address books write it, was missed, and "+1(415)555-0134" with it
        for text, masked in (("call +49 (30) 901820 after 5", "49******20"), ("fax +44 (20) 7946 0958", "44********58"),
                             ("my number is +91 (22) 2778 1234", "91********34"), ("+61 (2) 9374 4000 is work", "61*******00"),
                             ("ring +1(415)555-0134", "14*******34"), ("ring 0049 (30) 901820", "00********20")):
            with self.subTest(text=text):
                self.assertEqual([(f.kind, f.masked) for f in scan(text)], [("phone", masked)])
        for text in ("up +5 (12) today", "score +10 (2026) 12", "+3 (45) 6789 points", "a+1 (2) = 3"):
            with self.subTest(text=text):
                self.assertEqual(scan(text), [])

    def test_an_international_number_with_its_country_code_in_brackets_is_a_phone(self):
        # "(+44) 20 7946 0958" is how many web forms and signatures print a number; brackets were known around the trunk
        # 0 and the area code only, so the number passed the gate unless what was left looked like a national one
        for text, masked in (("call me on (+44) 20 7946 0958 after 5", "44********58"),
                             ("my number is (+91)-98765-43210", "91********10"), ("(+49)30901820 is work", "49******20"),
                             ("ring (0044) 20 7946 0958", "00**********58"),
                             ("fax (+44) (0)20 7946 0958", "44*********58"), ("text (+1) (415) 555-0134", "14*******34")):
            with self.subTest(text=text):
                self.assertEqual([(f.kind, f.masked) for f in scan(text)], [("phone", masked)])
        for text in ("a change of (+12) 345 points", "score (+3) 12 45", "error (0044) again", "ref (0012) 34"):
            with self.subTest(text=text):
                self.assertEqual(scan(text), [])

    def test_an_email_address_followed_by_an_underscore_is_found(self):
        # Markdown and chat tools write italics as _text_: the closing underscore is a word character, so the address did
        # not end at a word boundary and was missed
        for text in ("write to _jane.doe@example.com_ today", "__jane.doe@example.com__", "mail jane.doe@example.com_."):
            with self.subTest(text=text):
                self.assertEqual([f.kind for f in scan(text)], ["email"])
        for text in ("clone git@host.repo_name please", "tag user@build.v2_x"):
            with self.subTest(text=text):
                self.assertEqual(scan(text), [])

    def test_a_name_field_filled_in_capitals_is_found(self):
        # forms print "NAME: PRIYA SHAH" as often as "Name: Priya Shah"; only the second was read as a name
        for text, name in (("NAME: PRIYA SHAH\nORDER NEVER ARRIVED", "PRIYA SHAH"), ("Name: SEAN O'BRIEN", "SEAN O'BRIEN"),
                           ("order late\nCustomer Name: JAN DE VRIES", "JAN DE VRIES"), ("FULL NAME: Tom Brown", "Tom Brown"),
                           ("Name: \u00c9LODIE DURAND", "\u00c9LODIE DURAND")):
            with self.subTest(text=text):
                letters = name.replace(" ", "")
                self.assertEqual([(f.kind, f.masked) for f in scan(text)],
                                 [("name", letters[0] + "*" * (len(letters) - 2) + letters[-1])])
        # one word in capitals is as often an answer or a product as a person
        for text in ("Name: TBD", "NAME: N/A", "Name: NOT GIVEN", "NAME: SUPPORT TEAM", "Product name: USB HUB fails",
                     "USERNAME: PRIYA SHAH", "Name: ERROR E404"):
            with self.subTest(text=text):
                self.assertEqual(scan(text), [])

    def test_an_accent_written_as_a_combining_mark_reads_as_the_accented_letter(self):
        # text copied from a macOS file name or a PDF holds e and U+0301 for é. The mark is no letter to the patterns:
        # josé@example.com and Élodie Durand were missed in that form, and Zoë Brown was cut to "Zoe"
        import unicodedata
        for text in ("write to josé@example.com today", "Regards, Élodie Durand", "Hi Zoë Brown, the app crashes",
                     "Dear Ms Núñez, the refund never came"):
            decomposed = unicodedata.normalize("NFD", text)
            with self.subTest(text=text):
                self.assertNotEqual(decomposed, text)
                self.assertEqual(scan(decomposed), scan(text))
                self.assertEqual(len(scan(decomposed)), 1)

    def test_an_iban_after_a_reference_that_looks_like_the_start_of_one_is_found(self):
        # "AB12 iban GB82 WEST ..." fits the IBAN pattern from AB12 on: that run failed the checksum, and the search
        # went on after it, past the real IBAN it had swallowed
        for text in ("case AB12 iban GB82 WEST 1234 5698 7654 32", "TK45 from GB82 WEST 1234 5698 7654 32 please",
                     "AB12 CD34 GB82 WEST 1234 5698 7654 32"):
            with self.subTest(text=text):
                self.assertEqual([(f.kind, f.masked) for f in scan(text)], [("IBAN", "GB******************32")])
        two = "GB82 WEST 1234 5698 7654 32, BE68 5390 0754 7034"
        self.assertEqual([f.masked for f in scan(two)], ["GB******************32", "BE************34"])
        self.assertEqual(scan("case AB12 iban GB82 WEST 1234 5698 7654 33"), [])           # one digit off: no IBAN

    def test_a_card_with_dots_or_an_iban_with_dashes_between_its_groups_is_found(self):
        # a card took spaces and dashes, a phone dots too, and an IBAN spaces only: the same number typed with another
        # of these three separators passed the gate
        card, iban = ("payment card", "41************11"), ("IBAN", "GB******************32")
        for text, found in (("card 4111.1111.1111.1111 was charged twice", card), ("it is 4111.1111.1111.1111.", card),
                            ("IBAN GB82-WEST-1234-5698-7654-32 for the refund", iban),
                            ("iban gb82\u2011west\u20111234\u20115698\u20117654\u201132", iban),
                            ("refund to GB82-WEST-1234-5698-7654-32-please", iban)):
            with self.subTest(text=text):
                self.assertEqual([(f.kind, f.masked) for f in scan(text)], [found])
        for text in ("card 4111.1111.1111.1112", "hosts 4111.1111.1111.1111.1", "GB82-WEST-1234-5698-7654-33",
                     "request ab12cdef-1234-4567-89ab-0123456789ab", "build 2026.1228.4111.11"):
            with self.subTest(text=text):
                self.assertEqual(scan(text), [])
        import random
        import uuid                          # request ids are common in tickets, and none may look like an IBAN
        ids = random.Random(7)
        dashed = [f for _ in range(20000) for f in scan(str(uuid.UUID(int=ids.getrandbits(128)))) if f.kind == "IBAN"]
        self.assertEqual(dashed, [])

    def test_an_identifier_with_an_invisible_character_inside_is_found(self):
        # web pages put soft hyphens and zero-width spaces into long words and numbers so that they can wrap, and a
        # copy keeps them: the address or card looks whole in the ticket, but no pattern matched it
        for text, found in (("mail jane.doe@\u200bexample.\u200bcom today", ("email", "j******************m")),
                            ("mail jane.doe@exam\u00adple.com today", ("email", "j******************m")),
                            ("card 4111\u200b1111\u200b1111\u200b1111", ("payment card", "41************11")),
                            ("card 4111\u20601111\u20601111\u20601111", ("payment card", "41************11")),
                            ("my name is Pri\u00adya Shah", ("name", "P*******h"))):
            with self.subTest(text=ascii(text)):
                self.assertEqual([(f.kind, f.masked) for f in scan(text)], [found])
        # a zero-width space between two words still parts them
        self.assertEqual([f.kind for f in scan("call\u200b020 7946 0958\u200bafter 5")], ["phone"])
        self.assertEqual(scan("order\u200b 4821\u200b of 12\u00ad34"), [])
