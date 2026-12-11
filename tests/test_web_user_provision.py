from pathlib import Path
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'scripts'));sys.path.insert(0,str(ROOT/'backend'))
from create_web_user import provision
from app.core.security import hash_password,verify_password
class WebUserProvisionTests(unittest.TestCase):
    def test_requires_enabled_admin_and_does_not_overwrite_existing_accounts(self):
        admin=SimpleNamespace(role='admin',enabled=True,password_hash=hash_password('fixture-admin-password'))
        for role,enabled,password in [('viewer',True,'fixture-admin-password'),('admin',False,'fixture-admin-password'),('admin',True,'wrong')]:
            db=MagicMock();db.scalar.return_value=SimpleNamespace(role=role,enabled=enabled,password_hash=admin.password_hash)
            with self.assertRaises(ValueError): provision(db,'fixture',password,'operator-fixture','operator','fixture-new-password')
            db.add.assert_not_called();db.commit.assert_not_called()
        db=MagicMock();db.scalar.side_effect=[admin,123]
        with self.assertRaises(ValueError): provision(db,'fixture','fixture-admin-password','operator-fixture','operator','fixture-new-password')
        db.commit.assert_not_called()
    def test_password_is_hashed_and_provisioning_cannot_create_admin(self):
        admin=SimpleNamespace(role='admin',enabled=True,password_hash=hash_password('fixture-admin-password'))
        db=MagicMock();db.scalar.side_effect=[admin,None]
        provision(db,'fixture','fixture-admin-password','operator-fixture','operator','fixture-new-password')
        user=db.add.call_args.args[0]
        self.assertTrue(verify_password('fixture-new-password',user.password_hash));self.assertNotEqual(user.password_hash,'fixture-new-password')
        self.assertEqual(user.account_type,'web')
        db.commit.assert_called_once()
        app_db=MagicMock();app_db.scalar.side_effect=[admin,None]
        provision(app_db,'fixture','fixture-admin-password','app-fixture','viewer','fixture-new-password',account_type='app')
        self.assertEqual(app_db.add.call_args.args[0].account_type,'app')
        with self.assertRaises(ValueError): provision(MagicMock(),'fixture','fixture-admin-password','app-operator','operator','fixture-new-password',account_type='app')
        with self.assertRaises(ValueError): provision(db,'fixture','fixture-admin-password','other','admin','fixture-new-password')
    def test_five_character_password_boundary_matches_web_creation(self):
        import secrets
        password=secrets.token_urlsafe(8)[:5]
        admin=SimpleNamespace(role='admin',enabled=True,password_hash=hash_password('fixture-admin-password'))
        db=MagicMock();db.scalar.side_effect=[admin,None]
        provision(db,'fixture','fixture-admin-password','viewer-fixture','viewer',password)
        self.assertTrue(verify_password(password,db.add.call_args.args[0].password_hash))
        with self.assertRaises(ValueError):provision(MagicMock(),'fixture','fixture-admin-password','other','viewer',password[:4])
