"""Observed STOP for the commissioned S6 absolute PTZ profile (Python 3.5)."""
import math
import time


def native_pose(status):
    keys=('azimuth','elevation','absoluteZoom')
    values=[float(status[k]) for k in keys]
    if any(not math.isfinite(v) for v in values):
        raise ValueError('nonfinite PTZ status')
    if not (0<=values[0]<=3500 and 0<=values[1]<=900 and 10<=values[2]<=20):
        raise ValueError('status outside commissioned S6 profile')
    if any(abs(v-round(v))>1e-6 for v in values):
        raise ValueError('unexpected absolute PTZ units')
    return tuple(int(round(v)) for v in values)


def hold_body(pose):
    pan,tilt,zoom=pose
    return ('<PTZData version="2.0" xmlns="http://www.hikvision.com/ver20/XMLSchema">'
            '<AbsoluteHigh><elevation>{}</elevation><azimuth>{}</azimuth>'
            '<absoluteZoom>{}</absoluteZoom></AbsoluteHigh></PTZData>').format(tilt,pan,zoom).encode()


def stop_and_hold(camera, timeout=3., window=.8, interval=.1,
                  clock=time.monotonic, sleep=time.sleep):
    """Zero speed, replace the absolute target, then observe all axes.

    HTTP acknowledgement alone is never confirmation. The outer timeout bounds
    observations; an individual camera request retains its existing timeout.
    """
    if not 0.5<=window<timeout<=5. or not .05<=interval<=.25:
        raise ValueError('invalid STOP observation budget')
    started=clock();deadline=started+timeout
    report=dict(confirmed=False,acknowledged=False,hold_target=None,readbacks=[])
    try:
        camera.stop()
        target=native_pose(camera.status())
        report['hold_target']=list(target)
        camera.xml('/ISAPI/PTZCtrl/channels/1/absolute',hold_body(target))
        report['acknowledged']=True
        stable=[]
        while clock()<deadline:
            pose=native_pose(camera.status());stamp=clock()
            report['readbacks'].append(dict(seconds=stamp-started,native=list(pose)))
            near=all(abs(a-b)<=t for a,b,t in zip(pose,target,(2,2,0)))
            if not near:
                stable=[]
            else:
                stable.append((stamp,pose))
                if len(stable)>=3:
                    drift=[max(row[1][axis] for row in stable)-min(row[1][axis] for row in stable)
                           for axis in range(3)]
                    if any(d>t for d,t in zip(drift,(2,2,0))):
                        stable=[(stamp,pose)]
                    elif stamp-stable[0][0]>=window:
                        report.update(confirmed=True,reason='absolute_target_held_and_observed',
                                      stable_seconds=stamp-stable[0][0],native_drift=drift)
                        break
            sleep(min(interval,max(0.,deadline-clock())))
        if not report['confirmed']:report['reason']='three_axis_hold_not_observed'
    except Exception as exc:
        report['reason']='STOP_'+type(exc).__name__
    report['elapsed_seconds']=clock()-started
    return report
