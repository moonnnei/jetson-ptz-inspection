# -*- coding: utf-8 -*-
from __future__ import division
import math,unittest
import cv2,numpy as np
import best_effort as be


class EstimateTests(unittest.TestCase):
    def test_range_projection_preserves_unclipped_number_and_reason(self):
        original=dict(status='unreadable',value=None,reason='pointer_outside_calibrated_range')
        out=be.quantized(-1.5,0,500,'existing_pointer_range_projection',original)
        self.assertEqual(out['status'],'estimated');self.assertEqual(out['value'],0)
        self.assertEqual(out['degradation']['raw_value'],-1.5);self.assertEqual(out['precision_step'],10)
        self.assertEqual(original['value'],None);self.assertEqual(out['original_result']['reason'],original['reason'])

    def test_quantization_is_not_an_accuracy_claim_and_nan_has_no_number(self):
        original=dict(status='unreadable',value=None,reason='test')
        out=be.quantized(24.7,0,50,'test',original)
        self.assertEqual(out['value'],25);self.assertFalse(out['degradation']['step_is_error_bound'])
        self.assertIs(be.quantized(float('nan'),0,50,'test',original),original)

    def test_blank_image_is_not_fabricated_as_zero(self):
        blank=np.full((200,300,3),240,np.uint8);original=dict(status='unreadable',value=None)
        self.assertIs(be.estimate(blank,blank,dict(arc_span_deg=90),dict(range_min=0,range_max=50),original),original)

    def test_existing_nonzero_angle_is_converted_and_coarsened(self):
        image=np.zeros((200,300,3),np.uint8);image[50:150,50:250]=220
        out=be.estimate(image,image,dict(arc_span_deg=90,arc_start_deg=180),dict(range_min=0,range_max=50),
            dict(status='unreadable',angle_deg=225,value=None))
        self.assertEqual(out['value'],25);self.assertEqual(out['status'],'estimated')

    def test_relative_line_fallback_can_read_nonzero_without_tick_pivot(self):
        def picture(degrees):
            a=np.full((240,320,3),235,np.uint8);center=np.array([.69*320,.72*240])
            angle=math.radians(180+degrees);tip=center+130*np.array([math.cos(angle),math.sin(angle)])
            cv2.line(a,tuple(center.astype(int)),tuple(tip.astype(int)),(15,15,15),4)
            return a
        original_register=be.core.register
        # An exactly registered camera pair isolates pointer measurement here.
        be.core.register=lambda ref,image:dict(ok=True,warped=image)
        try:
            out=be.estimate(picture(30),picture(0),dict(arc_span_deg=90),dict(range_min=0,range_max=50),
                dict(status='unreadable',reason='profile_invalid:pivot',value=None))
            self.assertEqual(out['status'],'estimated');self.assertAlmostEqual(out['value'],17,delta=2)
            self.assertEqual(out['degradation']['method'],'reference_relative_pointer_axis')
        finally:be.core.register=original_register


if __name__=='__main__':unittest.main()
