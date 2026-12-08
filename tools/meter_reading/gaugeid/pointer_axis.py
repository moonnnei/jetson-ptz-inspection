"""Visible shaft / scale-ring intersection for a partly hidden physical pivot.

The scale fit supplies a virtual centre. The physical shaft need not pass
through it, especially in an oblique photo. Fit the visible middle of the shaft
and intersect its axis with the scale ring; do not integrate only its wide base
or follow a tip joined to printed ticks. No previous reading or zero image.
"""
from __future__ import division
import math
import cv2
import numpy as np


def detect(gray,bh,pivot,start,end,radius,text_tokens=()):
    h,w=gray.shape;p=np.asarray(pivot,float)
    yy,xx=np.indices(gray.shape);rr=np.hypot(xx-p[0],yy-p[1])
    angles=np.degrees(np.arctan2(yy-p[1],xx-p[0]))%360.
    # The middle band omits both the plastic pivot cover and outer graduations.
    mask=((bh>32)&(rr>.35*radius)&(rr<.82*radius)&
          (angles>start-9)&(angles<end+9)).astype('uint8')*255
    for token in text_tokens:
        quad=token.get('quad')
        if quad:cv2.fillPoly(mask,[np.rint(quad).astype('int32')],0)
    mask=cv2.morphologyEx(mask,cv2.MORPH_CLOSE,np.ones((3,3),np.uint8))
    count,labels,stats,unused=cv2.connectedComponentsWithStats(mask,8);candidates=[]
    for index in range(1,count):
        x,y,cw,ch,area=stats[index]
        if not 20<=area<=.06*w*h:continue
        ys,xs=np.where(labels==index);points=np.stack([xs,ys],1).astype('float64');mean=points.mean(0)
        unused,singular,vt=np.linalg.svd(points-mean,full_matrices=False);direction=vt[0]
        length=float(np.ptp((points-mean).dot(direction)))
        delta=p-mean;distance=abs(float(direction[0]*delta[1]-direction[1]*delta[0]))
        elongation=float(singular[0]/max(singular[1],1e-8));radii=np.linalg.norm(points-p,axis=1)
        if (not .10*w<length<.9*w or elongation<3 or distance>.15*w or
                radii.min()>.75*radius or radii.max()<.55*radius):continue
        relative=mean-p;linear=float(np.dot(relative,direction))
        discriminant=linear*linear-(float(np.dot(relative,relative))-radius*radius)
        if discriminant<=0:continue
        for sign in (-1,1):
            tip=mean+direction*(-linear+sign*math.sqrt(discriminant))
            angle=math.degrees(math.atan2(tip[1]-p[1],tip[0]-p[0]))%360.
            if not start-8<=angle<=end+8:continue
            candidates.append(dict(angle_deg=float(angle),source='shaft_axis_scale_intersection',
                line=dict(tip=tip.tolist(),length=length,n_segments=1),
                axis=dict(point=mean.tolist(),direction=direction.tolist(),ring_radius=radius,
                    pivot_is_virtual=True,perpendicular_distance=distance,elongation=elongation,
                    bbox=[int(x),int(y),int(x+cw),int(y+ch)]),
                score=length+.02*float(area)-2*distance))
    if not candidates:return None
    result=max(candidates,key=lambda row:row['score']);result['candidate_count']=len(candidates)
    return result
