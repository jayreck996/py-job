import sys
import unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'mac-mini'))
from form_fields import configured_value, matching_option
from apply_linkedin_job import keyword_match
try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None


class AnswerTests(unittest.TestCase):
    def test_phone_uses_supplied_value_for_generated_id(self):
        self.assertEqual(configured_value('Phone*', 'tel', {}, '0215551234', keyword_match), '0215551234')

    def test_missing_phone_stays_unknown(self):
        self.assertIsNone(configured_value('Phone*', 'tel', {}, '', keyword_match))

    def test_unknown_answer_is_not_invented(self):
        self.assertIsNone(configured_value('Salary requirement', 'number', {}, '', keyword_match))

    def test_yes_no_are_not_substring_matches(self):
        self.assertEqual(matching_option('No', ['Yes', 'No']), 1)
        self.assertIsNone(matching_option('Yes', ['Yes, with sponsorship', 'No']))

    def test_ambiguous_dropdown_requires_review(self):
        self.assertIsNone(matching_option('Auckland', ['Auckland CBD', 'Auckland North'] ))

    def test_labels_with_required_marker(self):
        self.assertEqual(keyword_match('Expected salary*', {'prefill': {'expected salary': '65000'}}), '65000')

    def test_profile_parses_and_contains_answers(self):
        from apply_linkedin_job import load_profile
        profile = load_profile()
        self.assertTrue(profile.get('prefill'))
        self.assertTrue(profile.get('screening_answers'))
        self.assertIsInstance(profile.get('autocomplete'), list)


@unittest.skipIf(sync_playwright is None, 'Playwright browser tests run on the Mac mini')
class BrowserFieldTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pw = sync_playwright().start()
        cls.browser = cls.pw.chromium.launch(channel='chrome', headless=True)

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.pw.stop()

    def setUp(self):
        self.page = self.browser.new_page()

    def tearDown(self):
        self.page.close()

    def fill(self, html, profile=None, phone=''):
        from form_fields import fill_fields
        self.page.set_content('<dialog open>' + html + '</dialog>')
        return fill_fields(self.page.query_selector('dialog'), self.page, profile or {}, phone, keyword_match)

    def test_conditional_field_is_rescanned(self):
        issues = self.fill("""<label>Phone<input type="tel" onchange="document.getElementById('extra').hidden=false"></label>
          <div id="extra" hidden><label>Email<input type="email" required></label></div>""",
          {'email': 'test@example.com'}, phone='0215551234')
        self.assertEqual(issues, [])
        self.assertEqual(self.page.locator('input[type=email]').input_value(), 'test@example.com')

    def test_custom_dropdown(self):
        issues = self.fill("""<button role="combobox" aria-label="Experience" aria-required="true" aria-controls="choices" onclick="document.getElementById('choices').hidden=false">Choose</button>
          <div id="choices" hidden><div role="option" onclick="this.parentElement.hidden=true">2 years</div></div>""",
          {'prefill': {'experience': '2 years'}})
        self.assertEqual(issues, [])

    def test_shared_question_aria_and_sibling_option_text(self):
        from field_contract import radio_record, check_radio
        self.page.set_content("""<dialog open>
          <div><div><input type="radio" name="rights" id="a" aria-label="Work rights in NZ?"><label for="a"></label></div><div><p>Citizen</p></div></div>
          <div><div><input type="radio" name="rights" style="display:none" id="b" aria-label="Work rights in NZ?"><label for="b"></label></div><label for="b"><p>Permanent resident</p></label></div>
        </dialog>""")
        controls=self.page.query_selector_all('input[type=radio]')
        field=radio_record(controls)
        self.assertEqual(field['question'],'Work rights in NZ?')
        self.assertEqual([o['label'] for o in field['options']],['Citizen','Permanent resident'])
        check_radio(controls[1])
        self.assertTrue(controls[1].is_checked())
        self.assertFalse(controls[0].is_checked())

    def test_single_page_phone_and_existing_cv(self):
        issues = self.fill('''<label for="_r_20_">Phone*</label><input id="_r_20_" type="tel" required>
          <div componentkey="easyApplyUploadedResumeRef"><input type="radio" name="cv" checked></div>''', phone='0215551234')
        self.assertEqual(issues, [])
        self.assertEqual(self.page.locator('input[type=tel]').input_value(), '0215551234')
        self.assertTrue(self.page.locator('input[type=radio]').is_checked())

    def test_unknown_required_field_blocks_and_optional_stays_blank(self):
        issues = self.fill('<label>Salary*<input type="number" required></label><label>Nickname<input></label>')
        self.assertTrue(any('Salary' in issue for issue in issues))
        self.assertEqual(self.page.locator('input').nth(0).input_value(), '')
        self.assertEqual(self.page.locator('input').nth(1).input_value(), '')

    def test_dropdown_and_radio_use_saved_answers(self):
        issues = self.fill('''<label>Experience*<select required><option value="">Select</option><option value="2">2 years</option></select></label>
          <fieldset><legend>Require sponsorship?</legend><label><input type="radio" name="sponsor" value="yes" required>Yes</label><label><input type="radio" name="sponsor" value="no">No</label></fieldset>''',
          {'screening_answers': {'experience': '2 years', 'require sponsorship': 'No'}})
        self.assertEqual(issues, [])
        self.assertEqual(self.page.locator('select').input_value(), '2')
        self.assertTrue(self.page.locator('input[value=no]').is_checked())

    def test_invalid_prefilled_value_blocks(self):
        issues = self.fill('<label>Email*<input type="email" required value="invalid"></label>')
        self.assertTrue(any('Email' in issue for issue in issues))

    def test_unknown_radio_does_not_pick_first(self):
        issues = self.fill('<fieldset><legend>Unconfigured question</legend><label><input type="radio" name="q">Yes</label><label><input type="radio" name="q">No</label></fieldset>')
        self.assertTrue(issues)
        self.assertEqual(self.page.locator('input:checked').count(), 0)

    def test_required_checkbox_needs_explicit_answer(self):
        issues = self.fill('<label><input type="checkbox" required>Unconfigured consent</label>')
        self.assertTrue(issues)
        self.assertFalse(self.page.locator('input').is_checked())

    def test_autocomplete_requires_matching_suggestion(self):
        issues = self.fill('<label>City*<input role="combobox" aria-autocomplete="list" required></label><div role="option">Auckland</div><div role="option">Wellington</div>', {'prefill': {'city': 'Auckland'}})
        self.assertEqual(issues, [])


if __name__ == '__main__':
    unittest.main()
