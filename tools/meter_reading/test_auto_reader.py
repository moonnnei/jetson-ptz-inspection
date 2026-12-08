"""Synthetic geometry contracts, not an OCR accuracy or field benchmark."""
import hashlib,math,unittest
import cv2
import numpy as np
from gaugeid import dial_reading, square_fan
from gaugeid import tokens,roi,infer

def drawing(value):
    img=np.full((320,320,3),240,np.uint8);p=(240,240)
    values=[0.,20.,50.,100.];angles=[180.,195.,230.,270.]
    for v in range(0,101,2):
        angle=math.radians(float(np.interp(v,values,angles)))
        r1=155 if v in values else 163
        cv2.line(img,(int(p[0]+r1*math.cos(angle)),int(p[1]+r1*math.sin(angle))),
            (int(p[0]+175*math.cos(angle)),int(p[1]+175*math.sin(angle))),(0,0,0),1)
    a=math.radians(float(np.interp(value,values,angles)))
    cv2.line(img,p,(int(p[0]+145*math.cos(a)),int(p[1]+145*math.sin(a))),(0,0,0),3)
    profile=dict(schema='square-fan-profile/1',engine=square_fan.ENGINE,image_size=[320,320],
        pivot=list(p),radius=145.,kernel=15,unit='A',range_min=0.,range_max=100.,
        anchors=[dict(angle=a,value=v) for a,v in zip(angles,values)],mapping='printed_anchor_piecewise',
        ticks=[],zero_source='printed_zero',tick_bins=20)
    profile['sha256']=square_fan.digest(profile)
    return img,profile

class AutomaticGeometryTests(unittest.TestCase):
    def test_dim_face_on_bright_background_is_native_cropped(self):
        image=np.full((400,400,3),245,np.uint8)
        cv2.rectangle(image,(100,100),(300,300),(25,25,25),7)
        cv2.rectangle(image,(105,105),(295,295),(125,125,125),-1)
        cv2.putText(image,'A',(120,145),cv2.FONT_HERSHEY_SIMPLEX,.7,(15,15,15),2)
        cv2.line(image,(260,260),(125,225),(0,0,0),3)
        face,box=roi.extract(image);x,y,r,b=box
        self.assertLess(r-x,260);self.assertGreater(r-x,170)
        self.assertTrue(x<110 and y<110 and r>290 and b>290)
        self.assertTrue(np.array_equal(face,image[y:b,x:r]))
    def test_normal_150_is_not_two_scale_labels_but_810_can_be(self):
        def make(text,x,y,w,h):
            return dict(text=text,cx=x,cy=y,w=w,h=h,angle=0.,score=.99,
                quad=[[x-w/2,y-h/2],[x+w/2,y-h/2],[x+w/2,y+h/2],[x-w/2,y+h/2]])
        numbers=infer.build_candidates([make('150',171,251,50,36)])[0]
        selected=square_fan.scale_numbers(numbers,[329,358])
        self.assertEqual([n['value'] for n in selected],[150.])
        numbers=infer.build_candidates([make('810',313,147,95,49)])[0]
        selected=square_fan.scale_numbers(numbers,[330,359])
        self.assertEqual({n['value'] for n in selected},{810.,8.,10.})
    def test_hidden_physical_axis_uses_shaft_scale_intersection(self):
        image,profile=drawing(35);image[:]=240
        angle=math.radians(215);tip=(int(240+174*math.cos(angle)),int(240+174*math.sin(angle)))
        physical=(250,270)
        cv2.line(image,physical,tip,(0,0,0),4)
        cv2.circle(image,physical,45,(240,240,240),-1)
        # A frame edge does not become the pointer.
        cv2.rectangle(image,(4,4),(315,315),(0,0,0),2)
        answers=[]
        for blur in (0.,.6,1.):
            sample=image if not blur else cv2.GaussianBlur(image,(5,5),blur)
            result=square_fan.read(sample,profile);answers.append(result['angle_deg'])
            self.assertEqual(result['diagnostics']['pointer']['source'],'shaft_axis_scale_intersection')
            self.assertLess(abs(result['angle_deg']-215),2.)
        self.assertLess(max(answers)-min(answers),1.5)
    def test_merged_eight_and_ten_and_lowercase_units_are_safe(self):
        token=dict(text='810',cx=100,cy=30,w=30,h=10,angle=0,score=.99)
        self.assertEqual([r['value'] for r in tokens.number_splits(token)],[8.,10.])
        self.assertEqual(tokens.kind_of(dict(text='t'))['unit'],'t')
        self.assertEqual(tokens.kind_of(dict(text='m'))['unit'],'m')
    def test_nonzero_piecewise_reading_uses_current_needle(self):
        readings=[]
        for value in (10,35,75):
            image,profile=drawing(value);r=square_fan.read(image,profile)
            self.assertLess(abs(r['value']-value),4.,r)
            self.assertFalse(r['reading_verified']);readings.append(r['value'])
        self.assertTrue(readings[0]<readings[1]<readings[2])
    def test_profile_tampering_is_rejected(self):
        image,profile=drawing(30);profile['range_max']=200
        with self.assertRaises(ValueError):square_fan.read(image,profile)
    def test_missing_unit_is_not_fabricated(self):
        image,unused=drawing(30)
        with self.assertRaisesRegex(ValueError,'requires_A_or_V'):
            square_fan.build(image,[],hashlib.sha256(b'image').hexdigest())


class ExtraDialTests(unittest.TestCase):
    def dial(self, pivot, labels, needle, unit, scale_radius, label_radius, secondary=()):
        image=np.full((480,480,3),235,np.uint8)
        text=[]
        def xy(angle,radius):
            angle=math.radians(angle)
            return tuple(round(value) for value in (pivot[0]+radius*math.cos(angle),pivot[1]+radius*math.sin(angle)))
        def mark(label, centre, colour=(0,0,0)):
            x,y=centre
            (w,h),_=cv2.getTextSize(label,cv2.FONT_HERSHEY_SIMPLEX,.52,2)
            cv2.putText(image,label,(x-w//2,y+h//2),cv2.FONT_HERSHEY_SIMPLEX,.52,colour,2)
            text.append(dict(text=label,score=.99,cx=x,cy=y,w=w,h=h,angle=0.,
                quad=[[x-w//2,y-h//2],[x+w//2,y-h//2],[x+w//2,y+h//2],[x-w//2,y+h//2]]))
        for a in range(int(labels[0][0]),int(labels[-1][0])+1,5):
            cv2.line(image,xy(a,scale_radius-11),xy(a,scale_radius),(0,0,0),2)
        for a,v in labels:
            cv2.line(image,xy(a,scale_radius-19),xy(a,scale_radius),(0,0,0),2)
            mark(v,xy(a,label_radius))
        for a,v in secondary:
            mark(v,xy(a,scale_radius+13),(4,4,200))
        if secondary:mark('psi',xy(63,scale_radius-15),(4,4,200))
        if unit=='cos φ':
            mark('cos',(125,110));text[-1]['text']=unit
        else:
            mark(unit[-1] if unit=='°C' else unit,(pivot[0],pivot[1]-32));text[-1]['text']=unit
        cv2.line(image,xy(needle+180,44),xy(needle,.89*scale_radius),(8,8,8),4)
        for a in [needle+180]:
            cv2.line(image,xy(a,14),xy(a,42),(8,8,8),12)
        kind,units=dial_reading.classify(text)
        profile=dial_reading.build(image,text,'sample',kind,units)
        profile['ocr_tokens']=text
        return dial_reading.read(image,profile)

    def test_pressure_prefers_mpa_and_ignores_counterweight(self):
        marks=list(zip((135,202.5,270,337.5,405),('0','0.4','0.8','1.2','1.6')))
        psi=list(zip((135,202.5,270,337.5,405),('0','58','116','174','232')))
        result=self.dial((240,240),marks,236,'MPa',189,152,secondary=psi)
        self.assertEqual(result['unit'],'MPa')
        self.assertAlmostEqual(result['value'],.60,delta=.04)

    def test_round_temperature_can_have_a_negative_minimum(self):
        marks=list(zip((135,189,243,297,351,405),('-20','20','60','100','140','180')))
        result=self.dial((240,240),marks,148,'°C',193,147)
        self.assertEqual(result['unit'],'°C')
        self.assertEqual(result['range_min'],-20.)
        self.assertAlmostEqual(result['value'],-10,delta=4)

    def test_power_factor_uses_position_to_disambiguate_same_number(self):
        marks=list(zip((180,203,225,247,270),('0.5','0.9','1','0.9','0.5')))
        for angle,direction in ((203,'leading'),(225,'unity'),(247,'lagging')):
            with self.subTest(direction=direction):
                result=self.dial((343,341),marks,angle,'cos φ',246,199)
                self.assertEqual(result['phase_direction'],direction)
                self.assertAlmostEqual(result['value'],1. if direction=='unity' else .9,delta=.04)


if __name__=='__main__':unittest.main()
