"""Conservative shared-view proposals; geometry never proves meter identity."""
import math
from planner import pose, motion_seconds, timed_stops

MODES=('daily','demo')


def projected_box(reference,target,projection):
    source=pose(reference['source_pose']);target=pose(target)
    w,h=reference['width'],reference['height']
    sign=projection['yaw_image_sign']
    vertical=-1 if reference['orientation']=='rotate0_from_raw' else 1
    fs=projection['focal_pixels']*source['zoom'];ft=projection['focal_pixels']*target['zoom']
    points=[]
    for x in (reference['bbox'][0],reference['bbox'][2]):
        for y in (reference['bbox'][1],reference['bbox'][3]):
            yaw=source['pan']-sign*math.degrees(math.atan((x-w/2.)/fs))
            pitch=source['tilt']-vertical*math.degrees(math.atan((y-h/2.)/math.hypot(fs,x-w/2.)))
            delta=target['pan']-yaw
            if abs(delta)>60 or abs(target['tilt']-pitch)>45:return None
            dx=sign*ft*math.tan(math.radians(delta))
            dy=vertical*math.hypot(ft,dx)*math.tan(math.radians(target['tilt']-pitch))
            points.append((w/2.+dx,h/2.+dy))
    return [round(min(p[0] for p in points),4),round(min(p[1] for p in points),4),
            round(max(p[0] for p in points),4),round(max(p[1] for p in points),4)]


def shared_views(stops,projection,anchor):
    remaining={s['id']:s for s in stops};views=[]
    while remaining:
        options=[]
        candidates=list(remaining.values())+[dict(id='current',pose=dict(anchor),anchor_candidate=True)]
        for host in candidates:
            members=[];boxes={};point=host['pose']
            for target in remaining.values():
                ref=target['reference'];ratio=point['zoom']/ref['source_pose']['zoom']
                if not .85<=ratio<=1.15:continue
                if abs(point['pan']-ref['source_pose']['pan'])>25 or abs(point['tilt']-ref['source_pose']['tilt'])>12:continue
                box=projected_box(ref,point,projection)
                if box is None:continue
                x,y,r,b=box;w,h=ref['width'],ref['height'];bw,bh=r-x,b-y
                if (min(bw,bh)<128 or x-.25*bw<.02*w or y-.25*bh<.02*h
                        or r+.25*bw>.98*w or b+.25*bh>.98*h):continue
                members.append(target['id']);boxes[target['id']]=box
            if host.get('anchor_candidate'):
                if not members:continue
            elif host['id'] not in members:members=[host['id']];boxes={}
            options.append((host,members,boxes))
        host,members,boxes=min(options,key=lambda o:(-len(o[1]),motion_seconds(anchor,o[0]['pose']),o[0]['id']))
        members=sorted(members)
        views.append(dict(id='view-'+host['id'],pose=dict(host['pose']),members=members,
                          projected_boxes=boxes,geometry_is_proposal_only=True))
        for key in members:remaining.pop(key)
    ordered,cost=timed_stops(views,anchor)
    return ordered,cost
