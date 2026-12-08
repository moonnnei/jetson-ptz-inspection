"""Artificial crop seams are pending evidence, never verified captures."""
import unittest
from scene_initialization_io import discovery_hypotheses

class DiscoveryHypothesisTests(unittest.TestCase):
    def row(self,**values):
        row=dict(bbox=[300,200,430,340],confidence=.81,internal_edge=True,
                 source='ncnn_initialization/shape_shape-06')
        row.update(values);return row
    def test_failed_expansion_keeps_original_only_as_provisional(self):
        rows=discovery_hypotheses([], [self.row()],2560,1440)
        self.assertEqual(len(rows),1)
        self.assertIn('/provisional_edge/',rows[0]['source'])
        self.assertNotIn('verified',rows[0])
        self.assertEqual(rows[0]['confidence'],.81)
    def test_complete_recheck_wins_even_with_lower_confidence(self):
        good=self.row(confidence=.35,internal_edge=False,source='ncnn_initialization/edge_recheck')
        self.assertEqual(discovery_hypotheses([good],[self.row()],2560,1440),[good])
    def test_weak_fragments_tiles_and_actual_frame_cuts_are_excluded(self):
        bad=[self.row(confidence=.59),self.row(source='ncnn_initialization/overlap_tile'),
             self.row(bbox=[0,200,100,340]),self.row(bbox=[300,200,320,210])]
        self.assertEqual(discovery_hypotheses([],bad,2560,1440),[])
    def test_distinct_neighboring_objects_are_not_merged(self):
        a=self.row();b=self.row(bbox=[440,210,570,350])
        self.assertEqual(len(discovery_hypotheses([],[a,b],2560,1440)),2)

if __name__=='__main__':unittest.main()
