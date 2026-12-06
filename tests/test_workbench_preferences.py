import tempfile
import unittest
from cphotos_gps.workbench.store import Store

class PreferenceTests(unittest.TestCase):
    def test_visibility_preference_defaults_hidden_and_survives_restart(self):
        with tempfile.TemporaryDirectory() as tmp:
            store=Store(tmp)
            self.assertTrue(store.preferences()['hide_non_gps'])
            store.set_preferences(False)
            self.assertFalse(Store(tmp).preferences()['hide_non_gps'])
            store.set_preferences(True)
            self.assertTrue(Store(tmp).preferences()['hide_non_gps'])

    def test_invalid_preference_cannot_change_visibility(self):
        with tempfile.TemporaryDirectory() as tmp:
            store=Store(tmp)
            for value in ('false',None,0,1,[]):
                with self.assertRaises(ValueError):store.set_preferences(value)
            self.assertTrue(store.preferences()['hide_non_gps'])
