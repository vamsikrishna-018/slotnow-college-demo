import os as _os
_os.environ.setdefault("SLOTNOW_DEMO_MODE", "1")
"""Run from project root: python -m unittest discover -s tests -p smoke.py"""
import unittest
from app import app
class Smoke(unittest.TestCase):
    def setUp(self): self.client=app.test_client()
    def test_public_pages(self):
        for path in ('/','/experience','/studio','/services','/booking','/login','/register','/sw.js','/static/manifest.json'):
            with self.subTest(path=path): self.assertEqual(self.client.get(path).status_code,200)
    def test_directory(self):
        response=self.client.get('/api/centers'); self.assertEqual(response.status_code,200)
        data=response.get_json(); self.assertEqual(data['count'],len(data['centers']))
    def test_private_pages(self):
        for path in ('/appointments','/profile','/admin'):
            self.assertEqual(self.client.get(path).status_code,302)
if __name__=='__main__': unittest.main()
