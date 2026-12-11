"""App distance formats must never confuse metres and firmware centimetres."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend'))
from app.core.errors import APIError
from app.services.app_routes import fixed_distance_steps
from app.schemas.gateway import Exchange


class AppRouteTests(unittest.TestCase):
    def test_new_app_empty_segments_use_target_and_signed_turns_exclude_total(self):
        self.assertEqual(fixed_distance_steps({'targetM':5,'segments':[]}), [{'action':'forward','value':500}])
        self.assertEqual(fixed_distance_steps({'targetM':2,'segments':[
            {'action':'fwd','value':1}, {'action':'turn','value':-90}, {'action':'fwd','value':1}]}),
            [{'action':'forward','value':100}, {'action':'left','value':90}, {'action':'forward','value':100}])
        self.assertEqual(fixed_distance_steps({'targetM':0,'segments':[{'action':'turn','value':90}]}),
                         [{'action':'right','value':90}])
        for angle in (True, '90', 0, 4, 181, -181, 90.5, float('nan'), float('inf'), 10**400):
            with self.subTest(angle=angle), self.assertRaises(APIError):
                fixed_distance_steps({'segments':[{'action':'turn','value':angle}]})

    def test_app_coordinate_conversion_matches_web_and_round_trips(self):
        from app.services.app_contract import coordinates
        # Same coordinate fixture used by the Web map implementation.
        original = (116.397128,39.916527)
        converted = coordinates(*original)
        self.assertAlmostEqual(converted[0],116.40337249402477,places=8)
        self.assertAlmostEqual(converted[1],39.91793074924595,places=8)
        restored = coordinates(*converted,inverse=True)
        for actual, expected in zip(restored,original):
            self.assertAlmostEqual(actual,expected,places=8)
        self.assertEqual(coordinates(-73.9,40.7),(-73.9,40.7))

    def test_binding_code_does_not_appear_in_protocol_model_repr(self):
        value = Exchange.model_validate({'device_code': 'TEST-ONLY', 'boot_id': '1' * 16,
            'request_seq': 1, 'nonce': '2' * 16, 'binding_code': 'private-test-code',
            'status': {'uptime_ms': 0, 'armed': False, 'moving': False, 'action': 'stopped', 'e1': 0, 'e2': 0}})
        self.assertNotIn('private-test-code', repr(value))

    def test_observed_app_five_metres_becomes_five_hundred_centimetres(self):
        value = {'segments': [{'action': 'fwd', 'value': 5}]}
        self.assertEqual(fixed_distance_steps(value), [{'action': 'forward', 'value': 500}])
        self.assertEqual(value, {'segments': [{'action': 'fwd', 'value': 5}]})

    def test_standard_target_and_fractional_app_distance_agree(self):
        self.assertEqual(fixed_distance_steps({'targetM': .3}), [{'action': 'forward', 'value': 30}])
        self.assertEqual(fixed_distance_steps({'segments': [{'action': 'forward', 'value': .3}]}),
                         fixed_distance_steps({'targetM': .3}))
        self.assertEqual(fixed_distance_steps({'segments': [{'action': 'fwd', 'value': 6}]}),
                         [{'action': 'forward', 'value': 500}, {'action': 'forward', 'value': 100}])

    def test_invalid_and_ambiguous_segments_are_rejected(self):
        invalid = [None, [], {}, [[{'action': 'fwd', 'value': 5}]],
                   [{'action': 'left', 'value': 5}], [{'action': 'bwd', 'value': 5}],
                   [{'action': 'fwd', 'value': 5, 'unit': 'cm'}],
                   *[[{'action': 'fwd', 'value': number}] for number in (True, '5', 0, -1, float('inf'), float('nan'), .001, 101, 10 ** 400)]]
        for segments in invalid:
            with self.subTest(segments=segments), self.assertRaises(APIError) as caught:
                fixed_distance_steps({'segments': segments})
            self.assertEqual(caught.exception.code, 'bad_request')
        for extra in ({'targetM': 4}, {'steps': [{'action': 'forward', 'value': 500}]}):
            with self.assertRaises(APIError):
                fixed_distance_steps({'segments': [{'action': 'fwd', 'value': 5}], **extra})

    def test_matching_total_and_segments_are_not_added_twice(self):
        value = {'targetM': 5, 'segments': [{'action': 'fwd', 'value': 5}]}
        self.assertEqual(fixed_distance_steps(value), [{'action': 'forward', 'value': 500}])
        self.assertEqual(value['targetM'], 5)
        self.assertEqual(fixed_distance_steps({'targetM': .3, 'segments': [
            {'action': 'fwd', 'value': .1}, {'action': 'forward', 'value': .2}]}),
            [{'action': 'forward', 'value': 10}, {'action': 'forward', 'value': 20}])

    def test_observed_twenty_metre_packet_parses_then_reports_firmware_limit(self):
        packet = {'type': 'task_start', 'kind': 'fixed_distance', 'targetM': 20, 'mode': 'auto',
                  'light': 'blink', 'segments': [{'action': 'fwd', 'value': 20}], 'lane': 1,
                  'device_code': 'CONE-M-001', 'ts': 1792412329496}
        with self.assertRaises(APIError) as caught:
            fixed_distance_steps(packet)
        self.assertEqual((caught.exception.status, caught.exception.code), (409, 'route_exceeds_firmware_budget'))
        self.assertIn('4步', caught.exception.message)
        self.assertIn('240.4秒', caught.exception.message)

    def test_conflicting_or_invalid_total_never_overrides_segments(self):
        for total in (4, 6, True, '5', 0, float('inf'), float('nan'), 10 ** 400):
            with self.subTest(total=total), self.assertRaises(APIError) as caught:
                fixed_distance_steps({'targetM': total, 'segments': [{'action': 'fwd', 'value': 5}]})
            self.assertEqual(caught.exception.code, 'bad_request')

    def test_firmware_budget_is_enforced_after_unit_conversion(self):
        for segments in ([{'action': 'fwd', 'value': 10}], [{'action': 'fwd', 'value': 1}] * 10):
            with self.assertRaises(APIError) as caught:
                fixed_distance_steps({'segments': segments})
            self.assertEqual((caught.exception.status, caught.exception.code), (409, 'route_exceeds_firmware_budget'))

    def test_missing_distance_is_reported_as_a_missing_field(self):
        with self.assertRaises(APIError) as caught:
            fixed_distance_steps({})
        self.assertIn('targetM', caught.exception.message)
        self.assertIn('缺少', caught.exception.message)
