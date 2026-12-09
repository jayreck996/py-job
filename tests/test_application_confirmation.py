import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'mac-mini'))
import check_applied as check
import apply_linkedin_job as apply


class ConfirmationTests(unittest.TestCase):
    def page(self, visible=(), hidden=()):
        page = Mock(url='https://www.linkedin.com/jobs/view/123/')
        page.query_selector_all.side_effect = lambda selector: (
            [Mock(is_visible=lambda: True)] if selector in visible else
            [Mock(is_visible=lambda: False)] if selector in hidden else [])
        return page

    def test_easy_apply_overrides_applied_indicator(self):
        page = self.page((check.EASY_APPLY_SEL, check.APPLIED_SEL))
        self.assertEqual(check.application_status(page)[0], 'needs-review')

    def test_missing_easy_apply_does_not_prove_submission(self):
        self.assertEqual(check.application_status(self.page())[0], 'needs-review')

    def test_explicit_confirmation(self):
        self.assertEqual(check.application_status(self.page((check.APPLIED_SEL,)))[0], 'applied')

    def test_hidden_confirmation_is_not_evidence(self):
        self.assertEqual(check.application_status(self.page(hidden=(check.APPLIED_SEL,)))[0], 'needs-review')

    def test_removed_posting_is_archived(self):
        self.assertEqual(check.application_status(self.page((check.REMOVED_SEL,)))[0], 'archived')

    def test_invalid_job_id_message_is_detected(self):
        self.assertIn("Job id provided may not be valid", check.REMOVED_SEL)
        page = self.page((check.REMOVED_SEL, check.APPLIED_SEL))
        self.assertEqual(check.application_status(page)[0], 'archived')

    def test_login_page_is_not_archived(self):
        page = self.page((check.REMOVED_SEL,))
        page.url = 'https://www.linkedin.com/login'
        self.assertEqual(check.application_status(page)[0], 'needs-review')

    def test_expired_session_is_unconfirmed(self):
        page = self.page((check.APPLIED_SEL,))
        page.url = 'https://www.linkedin.com/checkpoint/'
        self.assertEqual(check.application_status(page)[0], 'needs-review')

    @patch.object(apply.time, 'sleep')
    def test_single_page_submit_without_confirmation(self, sleep):
        page = self.page()
        modal = Mock()
        submit = Mock()
        modal.inner_text.return_value = 'Contact info Submit application'
        modal.query_selector_all.return_value = []
        modal.query_selector.side_effect = lambda selector: submit if 'Submit application' in selector else None
        # LinkedIn uses an alternative modal selector; the old code treated
        # absence of data-test-modal-id as proof that submission succeeded.
        page.query_selector.side_effect = lambda selector: (modal if selector == apply.MODAL_SEL else
                                                           submit if 'Submit application' in selector else None)
        with patch.object(apply, 'fill_fields', return_value=[]):
            status, notes = apply.handle_form(page, '', {}, max_pages=1)
        submit.click.assert_called_once()
        self.assertEqual(status, 'needs-review')
        self.assertIn('without explicit submission confirmation', notes)


if __name__ == '__main__':
    unittest.main()
