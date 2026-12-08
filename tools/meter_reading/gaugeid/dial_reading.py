"""Read circular pressure/temperature dials and centre-unity 6L2 power-factor dials."""
import math
import re

import cv2
import numpy as np

from . import geometry, imageio, infer, pointer_axis, square_fan, tokens as tk


SCHEMA = 'instrument-dial-profile/1'
ROUND_UNITS = {'MPa': 'MPa', 'kPa': 'kPa', 'Pa': 'Pa', 'bar': 'bar', 'psi': 'psi',
               'kgf/cm2': 'kgf/cm²', 'C': '°C', 'F': '°F'}
POWER_FACTOR = 'cos φ'
UNITY_TOLERANCE = 1.5


def classify(tokens):
    strong = [t for t in tokens if t.get('score', 0) >= .62]
    marks = [tk.normalize(t['text']).lower() for t in strong]
    if (any(re.fullmatch(r'cos[φϕфΦo0q∅θp]?', mark) for mark in marks)
            or ('超前' in marks and '滞后' in marks)):
        return 'power_factor', [t for t in strong if 'cos' in tk.normalize(t['text']).lower()]
    units = []
    pressure_label = any('压力' in mark for mark in marks)
    for token in strong:
        mark = tk.normalize(token['text']).lower()
        unit = tk.kind_of(token).get('unit')
        if pressure_label and mark in ('mp', 'mp:', 'mps') and token['score'] >= .76:
            unit = 'MPa'
        if unit in ROUND_UNITS:
            units.append(dict(token, unit=unit))
    units.sort(key=lambda u: (u['unit'] not in ('psi', 'F'), u['score']), reverse=True)
    return ('round', units) if units else (None, [])


def _grey_and_ink(image):
    grey = imageio.to_gray(image)
    kernel = max(9, int(.045 * grey.shape[1])) | 1
    return grey, imageio.blackhat(grey, kernel), kernel


def _pivot_candidates(grey, lines, square):
    height, width = grey.shape
    centre = (.72 * width, .72 * height) if square else (.5 * width, .5 * height)
    region = (*centre, (.44 if square else .26) * min(width, height))
    vote = geometry.vote_pivot(lines, width, height, region=region, max_comps=220,
                               cell=3, max_pairs=30000)
    if vote:
        yield geometry.refine_pivot_ls(lines, vote['center'], tol=2.5)['center']
        yield vote['center']
    yield centre


def _red_text(image, token):
    quad = token.get('quad') or []
    if not quad:
        return False
    height, width = image.shape[:2]
    x, y = np.maximum(0, np.floor(np.min(quad, axis=0)).astype(int))
    right, bottom = np.minimum([width, height], np.ceil(np.max(quad, axis=0)).astype(int))
    patch = image[y:bottom, x:right].astype(np.int16)
    if not patch.size:
        return False
    blue, green, red = patch.transpose(2, 0, 1)
    coloured = (red > blue + 16) & (red > green + 13)
    return float(np.mean(coloured)) >= .075


def _polar(number, pivot):
    dx, dy = number['cx'] - pivot[0], number['cy'] - pivot[1]
    return math.degrees(math.atan2(dy, dx)) % 360., math.hypot(dx, dy)


def _round_chain(numbers, pivot, width):
    readings = [(number, *_polar(number, pivot)) for number in numbers]
    radii = sorted({int(radius / (.045 * width)) for _, _, radius in readings
                    if .20 * width < radius < .55 * width})
    for band in radii:
        band_radius = (band + .5) * .045 * width
        ring = [row for row in readings if abs(row[2] - band_radius) <= .075 * width]
        if len(ring) < 3:
            continue
        angles = sorted(angle for _, angle, _ in ring)
        gap = max(range(len(angles)), key=lambda i: (angles[(i + 1) % len(angles)] - angles[i]) % 360.)
        origin = angles[(gap + 1) % len(angles)] - 2.
        rotated = []
        for number, angle, radius in ring:
            azimuth = math.radians(angle - origin)
            rotated.append(dict(number, cx=radius * math.cos(azimuth), cy=radius * math.sin(azimuth)))
        chain, _ = infer.select_chain(rotated, (0., 0.), slope_limit=3.2, minimum_span=105.)
        if chain and len(chain['seq']) >= 3:
            yield chain, origin


def _round_profile(image, grey, lines, numbers, units):
    width = grey.shape[1]
    # Prefer the metric/Celsius scale when both names are printed on the dial.
    primary = units[0]
    secondary = next((u for u in sorted(units, key=lambda u: -u['score'])
                      if (primary['unit'] == 'C' and u['unit'] == 'F') or
                      (primary['unit'] in ('MPa', 'kPa', 'Pa', 'bar', 'kgf/cm2') and u['unit'] == 'psi')), None)
    primary_red = _red_text(image, primary)
    other_colour = [n for n in numbers if _red_text(image, n) != primary_red]
    if ((secondary and _red_text(image, secondary) != primary_red) or
            (not primary_red and len(other_colour)>=2 and primary['unit'] in ('MPa','kPa','Pa','C'))):
        numbers = [n for n in numbers if _red_text(image, n) == primary_red]
        secondary = None
    pivots = list(_pivot_candidates(grey, lines, square=False))
    hubs = cv2.HoughCircles(cv2.medianBlur(grey, 5), cv2.HOUGH_GRADIENT, 1.2, .10*width,
                           param1=110, param2=22, minRadius=int(.014*width), maxRadius=int(.06*width))
    if hubs is not None:
        pivots[:0] = [[float(x),float(y)] for x,y,r in hubs[0] if
                      math.hypot(x-.5*width,y-.5*grey.shape[0])<.16*width][:4]
    circle = infer._pivot_from_labels(numbers, width)
    if circle and math.hypot(circle['center'][0] - .5 * width,
                             circle['center'][1] - .5 * grey.shape[0]) < .22 * width:
        pivots.append(circle['center'])
    best = None
    for index, pivot in enumerate(pivots):
        for chain, origin in _round_chain(numbers, pivot, width):
            radius = float(np.median([item['radius'] for item in chain['seq']]))
            unit_radius = _polar(primary, pivot)[1]
            if unit_radius > radius * 1.18:
                continue
            if secondary:
                other_radius = _polar(secondary, pivot)[1]
                if abs(other_radius - unit_radius) < .04 * width:
                    continue
                if (radius - .5 * (other_radius + unit_radius)) * (other_radius - unit_radius) >= 0:
                    continue
            seq = chain['seq']
            anchors = [dict(angle=float(item['angle'] + origin), value=item['value']) for item in seq]
            score = chain['score'] + (.4 if index == 0 else 0.) - .6 * (chain['slope_ratio'] - 1.)
            if best is None or score > best[0]:
                best = score, pivot, radius, anchors
    if best is None:
        raise ValueError('round_scale_unconfirmed')
    _, pivot, radius, anchors = best
    # Recover an obscured zero only for a positive pressure scale with at
    # least three labels compatible with one regular scale and a radial mark.
    if primary['unit'] in ('MPa','kPa','Pa','bar','psi','kgf/cm2') and anchors[0]['value']>0:
        angles = np.array([a['angle'] for a in anchors])
        values = np.array([a['value'] for a in anchors])
        slope = (angles[-1]-angles[0])/(values[-1]-values[0])
        if slope>0 and np.max(np.abs(angles-(angles[0]+slope*(values-values[0]))))<12:
            expected = angles[0]-slope*values[0]
            candidates=[]
            if 150<=angles[-1]-expected<=310 and angles[0]-expected<=85:
                for line in lines:
                    x,y=line['center']; dx,dy=x-pivot[0],y-pivot[1]
                    distance=abs(dx*line['dir'][1]-dy*line['dir'][0])
                    angle=geometry.unwrap_near(math.degrees(math.atan2(dy,dx)),expected)
                    if (expected-23<=angle<=expected+8 and distance<.025*width and
                            1.19*radius<math.hypot(dx,dy)<1.60*radius and
                            .020*width<=line['length']<=.067*width):
                        candidates.append(angle)
            if candidates:
                anchors.insert(0,dict(angle=float(min(candidates)),value=0.,source='zero_tick_and_printed_intervals'))
    # The scale ring is outside the printed numbers; the inner ray bands avoid
    # both the graduations and the short counterweight.
    return dict(pivot=list(map(float, pivot)), radius=1.16 * radius, anchors=anchors,
                unit=ROUND_UNITS[primary['unit']], unit_evidence=primary)


def _power_factor_profile(grey, ink, lines, numbers, mark):
    width = grey.shape[1]
    numbers = [n for n in numbers if any(abs(n['value'] - value) < 1e-5 for value in (.5, .9, 1.))]
    best = None
    for pivot in _pivot_candidates(grey, lines, square=True):
        rows = [(n, *_polar(n, pivot)) for n in numbers]
        for start in [row for row in rows if row[0]['value'] == .5 and 148 <= row[1] <= 194]:
            for end in [row for row in rows if row[0]['value'] == .5 and 252 <= row[1] <= 310]:
                span = end[1] - start[1]
                radius = .5 * (start[2] + end[2])
                if not 66 <= span <= 145 or not .27 * width < radius < .77 * width:
                    continue
                centre = .5 * (start[1] + end[1])
                left = [row for row in rows if row[0]['value'] == .9 and
                        start[1] + .12 * span < row[1] < centre - .06 * span and .66 * radius < row[2] < 1.32 * radius]
                right = [row for row in rows if row[0]['value'] == .9 and
                         centre + .06 * span < row[1] < end[1] - .12 * span and .66 * radius < row[2] < 1.32 * radius]
                if not left or not right:
                    continue
                a, b = max(left, key=lambda row: row[0]['score']), max(right, key=lambda row: row[0]['score'])
                middle = .5 * (a[1] + b[1])
                unity = [row for row in rows if row[0]['value'] == 1. and abs(row[1] - middle) < .11 * span
                         and .6 * radius < row[2] < 1.3 * radius]
                score = sum(row[0]['score'] for row in [start, a, b, end])
                score -= 2. * abs(start[2] - end[2]) / radius + abs(centre - middle) / 15.
                if best is None or score > best[0]:
                    best = score, pivot, radius, (start, a, b, end), middle, unity
    if best is None:
        raise ValueError('power_factor_scale_unconfirmed')
    _, pivot, radius, rows, middle, unity = best
    labels = [dict(angle=row[1], value=row[0]['value']) for row in rows]
    ticks = square_fan.tick_peaks(ink, pivot, radius, labels)
    for label in labels:
        nearby = [tick for tick in ticks if abs(tick['angle'] - label['angle']) <= 3.5]
        if nearby:
            label['angle'] = max(nearby, key=lambda tick: tick['strength'])['angle']
    middle = .5 * (labels[1]['angle'] + labels[2]['angle'])
    source = 'paired_0.9_ticks'
    if unity:
        candidate = max(unity, key=lambda row: row[0]['score'])[1]
        if abs(candidate - middle) <= 3.:
            middle, source = candidate, 'printed_unity_and_paired_ticks'
    labels.insert(2, dict(angle=middle, value=1.))
    return dict(pivot=list(map(float, pivot)), radius=1.20 * radius, anchors=labels,
                unit=POWER_FACTOR, unit_evidence=mark, unity_source=source)


def build(image, tokens, image_sha256, kind, evidence):
    grey, ink, kernel = _grey_and_ink(image)
    lines = square_fan.line_candidates(grey, ink)
    numbers = [n for n in infer.build_candidates(tokens)[0]
               if not n.get('split') and n['score'] >= .60 and math.isfinite(n['value'])]
    if kind == 'round':
        fields = _round_profile(image, grey, lines, numbers, evidence)
    else:
        fields = _power_factor_profile(grey, ink, lines, numbers, evidence)
    values = [a['value'] for a in fields['anchors']]
    fields.update(schema=SCHEMA, engine=square_fan.ENGINE, gauge_kind=kind, kernel=kernel,
                  image_sha256=image_sha256, image_size=list(grey.shape[::-1]), range_min=min(values),
                  range_max=max(values), physical_zero_reference_used=False)
    return fields


def _round_pointer(ink, pivot, radius, start, end, text_tokens, start_margin=4.):
    ink = ink.copy()
    for token in text_tokens:
        if token.get('quad'):
            cv2.fillPoly(ink, [np.rint(token['quad']).astype('int32')], 0)
    angles = np.linspace(start - start_margin, end + 4., int(4 * (end - start + start_margin + 4.)) + 1)
    radians = np.radians(angles)
    radii = np.linspace(.42 * radius, .83 * radius, 44)[:, None]
    x = (pivot[0] + radii * np.cos(radians)).astype('float32')
    y = (pivot[1] + radii * np.sin(radians)).astype('float32')
    rays = cv2.remap(ink, x, y, cv2.INTER_LINEAR, borderMode=cv2.BORDER_CONSTANT)
    support = np.minimum(np.mean(rays[:22] > 24, axis=0), np.mean(rays[22:] > 24, axis=0))
    score = np.convolve(support, [.2, .6, .2], mode='same')
    peak = int(np.argmax(score))
    if score[peak] < .38 or score[peak] - np.median(score) < .26:
        raise ValueError('dial_pointer_unconfirmed')
    isolated = np.abs(angles - angles[peak]) > 12.
    if np.any(isolated) and np.max(score[isolated]) >= .90 * score[peak]:
        raise ValueError('dial_pointer_ambiguous')
    return dict(angle_deg=float(angles[peak]), source='inner_and_outer_ray_support',
                support_frac=float(score[peak]))


def read(image, profile):
    grey = imageio.to_gray(image)
    if list(grey.shape[::-1]) != profile['image_size']:
        raise ValueError('automatic_profile_image_size_changed')
    ink = imageio.blackhat(grey, profile['kernel'])
    anchors = profile['anchors']
    xs, ys = [a['angle'] for a in anchors], [a['value'] for a in anchors]
    pivot, radius = profile['pivot'], profile['radius']
    power_factor = profile['gauge_kind'] == 'power_factor'
    start_margin = 6. if anchors[0].get('source')=='zero_tick_and_printed_intervals' else 3.
    tokens = profile.get('ocr_tokens', ())
    pointer = pointer_axis.detect(grey, ink, pivot, xs[0], xs[-1], radius, tokens) if power_factor else None
    if pointer is None:
        pointer = _round_pointer(ink, pivot, radius, xs[0], xs[-1], tokens, start_margin=start_margin)
    angle = geometry.unwrap_near(pointer['angle_deg'], .5 * (xs[0] + xs[-1]))
    if not xs[0] - start_margin <= angle <= xs[-1] + 3.:
        raise ValueError('dial_pointer_outside_printed_scale')
    method = 'printed_anchor_piecewise'
    direction = None
    if power_factor:
        phase_offsets = [-math.acos(ys[0]), -math.acos(ys[1]), 0., math.acos(ys[3]), math.acos(ys[4])]
        signed_phase = float(np.interp(angle, xs, phase_offsets))
        raw = math.cos(signed_phase)
        direction = 'unity' if abs(angle - xs[2]) <= UNITY_TOLERANCE else ('leading' if angle < xs[2] else 'lagging')
        value = 1. if direction == 'unity' else min(.99, round(raw, 2))
        step, method = .01, 'power_factor_phase_interpolation'
    else:
        raw = float(np.interp(angle, xs, ys))
        # Use roughly one hundred displayed steps over the verified interval.
        interval = profile['range_max'] - profile['range_min']
        step = 10. ** math.floor(math.log10(interval / 100.))
        value = max(profile['range_min'], min(profile['range_max'], round(round(raw / step) * step, 8)))
    result = dict(status='estimated', value=value, raw_value=raw, unit=profile['unit'],
                  gauge_kind=profile['gauge_kind'], reason='automatic_printed_scale_and_current_pointer',
                  range_min=profile['range_min'], range_max=profile['range_max'], angle_deg=angle,
                  precision_step=step, precision_scope='display_rounding_not_accuracy',
                  degradation=dict(method=method), diagnostics=dict(pointer=pointer, anchors=anchors, pivot=pivot),
                  engine=square_fan.ENGINE, reading_verified=False, accuracy_scope='not_accuracy_validated')
    if direction:
        result['phase_direction'] = direction
    return result
