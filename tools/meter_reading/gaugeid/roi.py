"""Locate the central meter face inside an already identity-checked crop.

Only native pixels are cropped. This is neither a scene detector nor identity
proof; the capture system must have selected and verified the instrument first.
"""
import math
import cv2
import numpy as np

REVISION='face_shaft_axis_v4'
def working_image(face):
    h,w=face.shape[:2];scale=480./w
    return cv2.resize(face,(480,int(round(h*scale))),interpolation=cv2.INTER_CUBIC)

def extract(image):
    h,w=image.shape[:2];gray=cv2.cvtColor(image,cv2.COLOR_BGR2GRAY)
    gray=cv2.GaussianBlur(gray,(3,3),0);rows=[]
    for lo,hi in ((40,120),(70,190)):
        edges=cv2.Canny(gray,lo,hi)
        edges=cv2.morphologyEx(edges,cv2.MORPH_CLOSE,np.ones((3,3),np.uint8))
        for c in cv2.findContours(edges,cv2.RETR_LIST,cv2.CHAIN_APPROX_SIMPLE)[-2]:
            x,y,cw,ch=cv2.boundingRect(c);fraction=cw*ch/float(w*h)
            if min(cw,ch)<48 or not .06<fraction<.91 or not .65<cw/float(ch)<1.55:continue
            if x<2 or y<2 or x+cw>w-2 or y+ch>h-2:continue
            distance=math.hypot((x+cw/2.-w/2.)/w,(y+ch/2.-h/2.)/h)
            if distance>.20:continue
            fill=abs(cv2.contourArea(c))/float(cw*ch)
            if fill<.45:continue
            patch=gray[y:y+ch,x:x+cw]
            # Bright furniture behind an underexposed dial must not define
            # what counts as white *inside* this candidate face.
            local_otsu,unused=cv2.threshold(patch,0,255,cv2.THRESH_BINARY+cv2.THRESH_OTSU)
            if float((patch>local_otsu).mean())<.22 or float(patch.std())<12:continue
            score=fill+.6*math.sqrt(fraction)-3*distance
            rows.append((score,[x,y,x+cw,y+ch]))
    if not rows:return image,[0,0,w,h]
    score,box=max(rows,key=lambda r:r[0]);x,y,r,b=box
    dx=(r-x)*.055;dy=(b-y)*.055
    box=[max(0,int(x-dx)),max(0,int(y-dy)),min(w,int(math.ceil(r+dx))),min(h,int(math.ceil(b+dy)))]
    x,y,r,b=box;return image[y:b,x:r],box
