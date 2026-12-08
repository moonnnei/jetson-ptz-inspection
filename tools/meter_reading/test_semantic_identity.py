"""Static identity requires scale details, not simply an A/V character."""
import unittest
from semantic_identity import compare
class SemanticIdentityTests(unittest.TestCase):
    def item(self,unit='A',values=(10,20,30,40,50)):return dict(unit=unit,values=list(values))
    def test_matching_static_scale_is_independent_of_needle(self):
        self.assertTrue(compare(self.item(),self.item())['accepted'])
    def test_wrong_unit_wrong_max_and_two_labels_fail(self):
        for b in (self.item('V'),self.item(values=(10,20,30,40)),self.item(values=(40,50))):
            self.assertFalse(compare(self.item(),b)['accepted'])
if __name__=='__main__':unittest.main()
