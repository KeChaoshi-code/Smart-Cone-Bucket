"""Position relay input boundaries; no live device or database required."""
from pathlib import Path
import sys
import unittest

from pydantic import ValidationError

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend'))
from app.schemas.app_positions import AppPositionReport


class AppPositionSchemaTests(unittest.TestCase):
    def test_explicit_coordinate_system_sampling_clock_and_finite_measurements(self):
        packet = dict(sample_id='gps-1', device_code='CONE-M-001', device_type='master_cone',
                      coordinate_system='WGS84', longitude=104.0668, latitude=30.5728,
                      recorded_at='2026-12-10T15:30:00+08:00')
        self.assertEqual(AppPositionReport.model_validate(packet).recorded_at.utcoffset().total_seconds(), 28800)
        invalid = [dict(coordinate_system='BD09'), dict(coordinate_system=None), dict(latitude=True),
                   dict(longitude='104.1'), dict(latitude=91), dict(longitude=float('inf')),
                   dict(position_accuracy=-1), dict(speed=float('nan')), dict(heading=360),
                   dict(recorded_at='2026-12-10T15:30:00'), dict(recorded_at=1796887800000),
                   dict(sample_id='  '), dict(device_type='triangle'), dict(source='phone'),
                   dict(user_id=1), dict(online=True), dict(binding_code='123456')]
        for fields in invalid:
            with self.subTest(fields=fields), self.assertRaises(ValidationError):
                AppPositionReport.model_validate({**packet, **fields})
        for missing in ('sample_id', 'device_code', 'device_type', 'coordinate_system', 'recorded_at'):
            with self.subTest(missing=missing), self.assertRaises(ValidationError):
                AppPositionReport.model_validate({k: v for k, v in packet.items() if k != missing})
