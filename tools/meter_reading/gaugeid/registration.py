"""Reference registration, using static face features rather than pointer angle.

Optional reference image must belong to the selected instrument. No network IO.
Python 3.5 / OpenCV compatible; no dependency on OCR.
"""
from __future__ import division
import cv2
import numpy as np
import hashlib

def register(reference, target):
    h,w=reference.shape[:2]
    if reference.shape==target.shape and np.array_equal(reference,target):
        return target, {"method":"identical_pixels"}
    a=cv2.cvtColor(reference,cv2.COLOR_BGR2GRAY)
    b=cv2.cvtColor(target,cv2.COLOR_BGR2GRAY)
    orb=cv2.ORB_create(nfeatures=1600,edgeThreshold=12)
    ka,da=orb.detectAndCompute(a,None);kb,db=orb.detectAndCompute(b,None)
    if da is None or db is None:raise ValueError('registration_features_missing')
    matches=cv2.BFMatcher(cv2.NORM_HAMMING).knnMatch(db,da,k=2)
    good=[pair[0] for pair in matches if len(pair)==2 and pair[0].distance<0.72*pair[1].distance]
    if len(good)<12:raise ValueError('registration_matches_insufficient')
    src=np.float32([kb[m.queryIdx].pt for m in good]);dst=np.float32([ka[m.trainIdx].pt for m in good])
    matrix,mask=cv2.findHomography(src,dst,cv2.RANSAC,2.5)
    if matrix is None or mask is None or int(mask.sum())<12:raise ValueError('registration_inliers_insufficient')
    pts=dst[mask.ravel().astype(bool)]
    if np.ptp(pts[:,0])<0.25*w or np.ptp(pts[:,1])<0.25*h:raise ValueError('registration_coverage_insufficient')
    corners=np.float32([[[0,0],[target.shape[1],0],[target.shape[1],target.shape[0]],[0,target.shape[0]]]])
    quad=cv2.perspectiveTransform(corners,matrix)[0]
    area=abs(cv2.contourArea(quad))
    if not np.isfinite(matrix).all() or not 0.2*w*h<area<5*w*h:raise ValueError('registration_geometry_invalid')
    aligned=cv2.warpPerspective(target,matrix,(w,h),flags=cv2.INTER_LINEAR,borderMode=cv2.BORDER_REPLICATE)
    return aligned,{"method":"orb_homography","inliers":int(mask.sum()),"matches":len(good),"matrix":matrix.tolist()}
