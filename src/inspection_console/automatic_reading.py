"""Automatic reading task contract. Standard library; no camera/OCR imports."""
import copy,json,math
AUTO_ENGINE='square_fan_auto_v1'
READER_REVISION='multi_instrument_dial_v1'
POWER_FACTOR_UNIT='cos φ'
PHASE_DIRECTIONS=('leading','lagging','unity')
ROUND_UNITS=('MPa','kPa','Pa','bar','psi','kgf/cm²','°C','°F')

def request_profile(asset,target,binding,digest):
    cache=asset.get('automatic_reading_profile') or {}
    if cache.get('preset_binding')!=binding:cache={}
    result=dict(schema_version=1,engine=AUTO_ENGINE,instrument_id=asset['id'],map_id=asset['map_id'],
        enabled=True,range_min=None,range_max=None,unit=None,zero_confirmed=False,
        preset_binding=binding,reference=copy.deepcopy(cache.get('reference') or target),
        auto_metadata=copy.deepcopy(cache.get('metadata')),accuracy_validated=False,reader_revision=READER_REVISION)
    result['sha256']=digest(result);return result

def _finite(value):
    return type(value) in (int,float) and math.isfinite(value)


def _dial_valid(meta,result):
    anchors=meta['anchors']
    angles=[a['angle'] for a in anchors]
    values=[a['value'] for a in anchors]
    if len(anchors)<3 or not all(_finite(x) for x in angles+values):
        return False
    if not all(a<b for a,b in zip(angles,angles[1:])):
        return False
    if (meta['range_min'],meta['range_max'])!=(min(values),max(values)):
        return False
    gauge_kind=meta.get('gauge_kind')
    if gauge_kind!=result.get('gauge_kind'):
        return False
    if gauge_kind=='round':
        return (meta['unit'] in ROUND_UNITS and 105<=angles[-1]-angles[0]<=350 and
                (all(a<b for a,b in zip(values,values[1:])) or all(a>b for a,b in zip(values,values[1:]))) and
                result.get('phase_direction') is None)
    if gauge_kind!='power_factor' or meta['unit']!=POWER_FACTOR_UNIT or values!=[.5,.9,1.,.9,.5]:
        return False
    angle=result.get('angle_deg')
    if not _finite(angle) or not angles[0]-3<=angle<=angles[-1]+3:
        return False
    direction='unity' if abs(angle-angles[2])<=1.5 else ('leading' if angle<angles[2] else 'lagging')
    return result.get('phase_direction')==direction and (result['value']==1.)==(direction=='unity')


def validate_result(task,result,digest):
    try:
        p=task['profile'];meta=result['auto_metadata'];reference=result['auto_reference']
        if not isinstance(meta,dict) or len(json.dumps(meta,allow_nan=False))>100000:return False
        data=dict(meta);sha=data.pop('sha256',None)
        if (sha!=digest(data) or meta.get('engine')!=AUTO_ENGINE
            or meta.get('physical_zero_reference_used') is not False):return False
        if reference not in (p['reference'],task['target']):return False
        if meta.get('image_sha256')!=reference['crop_sha256']:return False
        bounds=[meta.get('range_min'),meta.get('range_max')];v=result.get('value')
        if not all(_finite(x) for x in bounds+[v]):return False
        if not -1e9<=bounds[0]<bounds[1]<=1e9 or not bounds[0]<=v<=bounds[1]:return False
        if result.get('unit')!=meta['unit']:return False
        if result.get('profile_sha256')!=p['sha256'] or result.get('crop_sha256')!=task['target']['crop_sha256']:return False
        if meta.get('schema')=='instrument-dial-profile/1':
            return _dial_valid(meta,result)
        anchors=meta.get('anchors',[])
        return (meta.get('schema')=='square-fan-profile/1' and meta['unit'] in ('A','V') and bounds[0]==0 and
                result.get('phase_direction') is None and len(anchors)>=3 and all(_finite(a.get('value')) for a in anchors))
    except (KeyError,TypeError,ValueError,OverflowError):return False
