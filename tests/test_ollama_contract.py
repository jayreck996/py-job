import sys,json,io,unittest
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'mac-mini'))
import ollama_answers as module

class ContractTests(unittest.TestCase):
    def setUp(self):
        module._select.cache_clear()
        self.profile=json.dumps({'screening_answers':{'currently in new zealand':'Yes'}})

    def call(self, response):
        raw=json.dumps({'message':{'content':json.dumps(response)}}).encode()
        with patch.object(module.urllib.request,'urlopen',return_value=io.BytesIO(raw)):
            return module._select('Are you currently in New Zealand?',self.profile,('Yes','No'))

    def valid(self, **changes):
        return dict(dict(field_id=module.field_record('Are you currently in New Zealand?', 'select', ('Yes','No'))['field_id'],preset_key='p0',selected_option='Yes',needs_review=False,reason='Confirmed NZ location'),**changes)

    def test_valid_selection(self):
        self.assertEqual(self.call(self.valid())['selected_option'],'Yes')

    def test_unknown_key(self):
        self.assertNotIn('selected_option',self.call(self.valid(preset_key='screening_answers')))

    def test_unknown_option(self):
        self.assertNotIn('selected_option',self.call(self.valid(selected_option='Maybe')))

    def test_wrong_boolean_type(self):
        self.assertNotIn('selected_option',self.call(self.valid(needs_review='false')))

    def test_missing_field(self):
        data=self.valid();del data['reason']
        self.assertNotIn('selected_option',self.call(data))

    def test_review_requested(self):
        self.assertNotIn('selected_option',self.call(self.valid(needs_review=True)))

    def test_opposite_answer(self):
        self.assertNotIn('selected_option',self.call(self.valid(selected_option='No')))

    def test_duplicate_labels_block_without_inference(self):
        with patch.object(module.urllib.request,'urlopen') as network:
            self.assertIn('reason',module._select('Work rights?',self.profile,('Same','Same')))
            network.assert_not_called()

    def test_unextracted_question_blocks(self):
        self.assertIn('reason',module._select('Unanswered radio question',self.profile,('Yes','No')))

class FieldRecordTests(unittest.TestCase):
    def test_all_supported_types_round_trip(self):
        from field_contract import TYPES, field_record
        for kind in TYPES:
            with self.subTest(kind=kind):
                record=field_record("Example question",kind,("A","B"),True,{"min":"0"})
                restored=json.loads(json.dumps(record))
                self.assertEqual(restored,record)
                self.assertEqual(restored["type"],kind)
                self.assertEqual(restored["options"][1],{"id":"o1","label":"B"})

    def test_cross_field_response_is_rejected(self):
        test=ContractTests()
        test.setUp()
        result=test.call(test.valid(field_id="different"))
        self.assertNotIn("selected_option",result)
