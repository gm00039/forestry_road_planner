"""Suggest centreline grade breaks on a uniformly sampled ground profile."""
from bisect import bisect_left
from math import ceil


def smart_stations(heights, length, minimum, maximum, threshold):
    if minimum > maximum:
        raise ValueError("Minimum section length exceeds the maximum station interval.")
    if length <= minimum:
        return [0, length], set()

    def feasible(span):
        return ceil(span / maximum - 1e-12) * minimum <= span + 1e-8

    if not feasible(length):
        raise ValueError("This road length cannot fit both spacing limits. Reduce the minimum or increase the maximum.")

    step = length / (len(heights)-1)
    half = max(1, ceil(minimum / (2*step) - 1e-10))
    radius = 2*half
    candidates = []
    scores = {}
    for i in range(radius, len(heights)-radius):
        window = heights[i-radius:i+radius+1]
        if None in window:
            continue
        a, b, c, d, e = window[::half]
        # Estimate both grades independently of the candidate elevation.
        # A single anomalous centre sample cannot create a grade break.
        run = half * step
        change = 100*abs((e-d)-(b-a))/run
        if change <= threshold + 1e-6:
            continue
        predicted = ((2*b-a) + (2*d-e))/2
        if abs(c-predicted) > 0.12*change/100*radius*step + 1e-6:
            continue
        single = split = 0.0
        for j,z in enumerate(window):
            t = j/radius
            estimate = a+(c-a)*t if j <= radius else c+(e-c)*(t-1)
            single += (z-(a+(e-a)*t/2))**2
            split += (z-estimate)**2
        if single > 1e-12 and split < 0.25*single:
            scores[i] = single-split
    for i, score in scores.items():
        if score > scores.get(i-1, 0) and score >= scores.get(i+1, 0):
            candidates.append((score, i*step))

    anchors = [0, length]
    for _, distance in sorted(candidates, reverse=True):
        k = bisect_left(anchors, distance)
        if feasible(distance-anchors[k-1]) and feasible(anchors[k]-distance):
            anchors.insert(k, distance)

    stations = [0]
    breaks = set()
    nominal = maximum
    for end in anchors[1:]:
        while nominal < end - 1e-8:
            if nominal-stations[-1] >= minimum and feasible(end-nominal):
                stations.append(nominal)
            nominal += maximum
        # Distribute any remaining gap where the regular grid cannot fit.
        start = stations[-1]
        pieces = max(1, ceil((end-start)/maximum-1e-12))
        stations.extend(start+(end-start)*j/pieces for j in range(1,pieces))
        stations.append(end)
        if end != length:
            breaks.add(len(stations)-1)
        if nominal-end < minimum:
            nominal = end+maximum
    return stations, breaks
