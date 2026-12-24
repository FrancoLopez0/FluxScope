"""Local short-line coupling screening with an ideal image plane.

Coordinates are mm. The source and victim currents follow ordered polylines.
This model does not infer a physical reference plane or solve a transmission line.
"""
import math
import re
from collections import defaultdict

MU0_OVER_4PI = 1e-7
EPS0 = 8.8541878128e-12


def _segments(points):
    return [(a, b) for a, b in zip(points, points[1:]) if math.dist(a, b) > 1e-9]


def _distance(a, b, c, d):
    def cross(p, q, r):
        return (q[0]-p[0])*(r[1]-p[1]) - (q[1]-p[1])*(r[0]-p[0])
    if (cross(a, b, c)*cross(a, b, d) < 0 and
            cross(c, d, a)*cross(c, d, b) < 0):
        return 0.0
    def point_segment(p, q, r):
        x, y = r[0]-q[0], r[1]-q[1]
        t = max(0, min(1, ((p[0]-q[0])*x + (p[1]-q[1])*y) / max(x*x+y*y, 1e-30)))
        return math.hypot(p[0]-q[0]-t*x, p[1]-q[1]-t*y)
    return min(point_segment(a, c, d), point_segment(b, c, d),
               point_segment(c, a, b), point_segment(d, a, b))


def victim_routes(selection):
    """Group exact-endpoint, same-layer chains; split branches conservatively."""
    groups = defaultdict(list)
    for item in selection["context"]:
        if (item["kind"] != "track" or item.get("net") == selection["net"]
                or not item.get("net") or len(item["points"]) != 2):
            continue
        name = item["net"].split("/")[-1].upper()
        if re.search(r"(^|[_+\-])(A?GND|D?GND|P?GND|VCC|VDD|VSS)([_+\-]|$)", name) or name.startswith("+"):
            continue
        groups[(item["net"], item["layer"])].append(item)
    routes = []
    for (net, layer), items in groups.items():
        incident = defaultdict(list)
        ends = [(tuple(i["points"][0]), tuple(i["points"][1])) for i in items]
        for i, (a, b) in enumerate(ends):
            incident[a].append(i)
            incident[b].append(i)
        visited = set()
        # Start at endpoints and junctions, then visit remaining closed chains.
        starts = [(i, p) for p, ids in incident.items() if len(ids) != 2 for i in ids]
        starts += [(i, a) for i, (a, _) in enumerate(ends)]
        for i, start in starts:
            if i in visited:
                continue
            points, widths = [start], []
            while i not in visited:
                visited.add(i)
                a, b = ends[i]
                nxt = b if points[-1] == a else a
                points.append(nxt)
                widths.append((items[i]["width"], math.dist(a, b)))
                if len(incident[nxt]) != 2:
                    break
                options = [j for j in incident[nxt] if j not in visited]
                if not options:
                    break
                i = options[0]
            if widths and sum(math.dist(a, b) for a, b in _segments(points)) > 1e-6:
                routes.append(dict(net=net, layer=layer, points=points,
                                   width=sum(w*l for w, l in widths)/max(1e-9, sum(l for _, l in widths))))
    return routes


def _quadrature(a, b, step):
    """Three-point Gauss quadrature for the outer line integral."""
    length = math.dist(a, b)
    n = max(1, min(2048, math.ceil(length/step)))
    nodes = ((0.1127016654, 5/18), (0.5, 4/9), (0.8872983346, 5/18))
    dx, dy = (b[0]-a[0])/n, (b[1]-a[1])/n
    return [(a[0]+(i+t)*dx, a[1]+(i+t)*dy, w/n)
            for i in range(n) for t, w in nodes]


def _parallel_overlap(a, b, c, d):
    length = math.dist(a, b)
    other = math.dist(c, d)
    if not length or not other:
        return []
    ux, uy = (b[0]-a[0])/length, (b[1]-a[1])/length
    vx, vy = (d[0]-c[0])/other, (d[1]-c[1])/other
    cosine = abs(ux*vx+uy*vy)
    if cosine < 0.98:
        return []
    t1, t2 = ((p[0]-a[0])*ux+(p[1]-a[1])*uy for p in (c, d))
    lo, hi = max(0, min(t1, t2)), min(length, max(t1, t2))
    if hi <= lo:
        return []
    count = max(1, math.ceil((hi-lo)/0.5))
    out = []
    for i in range(count):
        t = lo+(i+0.5)*(hi-lo)/count
        x, y = a[0]+t*ux, a[1]+t*uy
        along = max(0, min(other, (x-c[0])*vx+(y-c[1])*vy))
        dist = math.hypot(x-c[0]-along*vx, y-c[1]-along*vy)
        out.append((dist, (hi-lo)*cosine/count))
    return out


def estimate_pair(source, victim, h_mm, er, frequency, amps, volts, load, dz=0):
    """Return separate magnetic open-circuit and loaded electric RMS estimates."""
    h = h_mm
    if h <= 0 or dz >= h or er <= 0 or load <= 0:
        raise ValueError("Reference plane must lie beyond both tracks.")
    sr = max(0.005, source["width"]/4)
    vr = max(0.005, victim["width"]/4)
    # Equivalent round-wire radii, limited to keep the image model defined.
    sr = min(sr, 0.45*h)
    vr = min(vr, 0.45*(h-dz))
    pself_s = math.log(2*h/sr)
    pself_v = math.log(2*(h-dz)/vr)
    pvscale = 2*math.pi*EPS0*er
    cv = pvscale/pself_v * sum(math.dist(a, b) for a, b in _segments(victim["points"]))*1e-3
    mutual_c = 0.0
    mutual_integral = 0.0
    nearest = float("inf")
    ssegs, vsegs = _segments(source["points"]), _segments(victim["points"])
    for a, b in ssegs:
        for c, d in vsegs:
            dist = _distance(a, b, c, d)
            nearest = min(nearest, dist)
            # Image subtraction decays at large distance. Bound work on large boards.
            if dist > max(5.0, 10*h):
                continue
            ux, uy = b[0]-a[0], b[1]-a[1]
            vx, vy = d[0]-c[0], d[1]-c[1]
            dot = ux*vx+uy*vy
            if abs(dot) > 1e-12:
                # Integrate the victim analytically along its line. Refine the
                # outer integral near a close approach, where the kernel peaks.
                step = min(2.0, max(0.025, math.hypot(dist, dz, sr+vr)/3))
                qa = _quadrature(a, b, step)
                lv = math.dist(c, d)
                ex, ey = vx/lv, vy/lv
                integral = 0.0
                for x, y, w in qa:
                    rx, ry = x-c[0], y-c[1]
                    t = rx*ex+ry*ey
                    perpendicular = max(0, rx*rx+ry*ry-t*t)
                    rho = max(sr+vr, math.sqrt(perpendicular+dz*dz))
                    image = math.sqrt(perpendicular+(2*h-dz)**2)
                    def line_integral(r):
                        return (math.asinh((lv-t)/r)+math.asinh(t/r))/lv
                    integral += w*(line_integral(rho)-line_integral(image))
                mutual_integral += dot*integral*1e-3
            for local_dist, overlap in _parallel_overlap(a, b, c, d):
                direct = max(math.sqrt(local_dist*local_dist+dz*dz), sr+vr)
                image = math.sqrt(local_dist*local_dist+(2*h-dz)**2)
                pm = max(0, math.log(image/direct))
                det = pself_s*pself_v-pm*pm
                if det > 1e-9:
                    mutual_c += pvscale*pm/det * overlap*1e-3
                    # Replace isolated victim self capacitance on this overlap
                    # with the diagonal of the two-conductor C matrix.
                    cv += pvscale*(pself_s/det-1/pself_v)*overlap*1e-3
    mutual_l = MU0_OVER_4PI*mutual_integral
    omega = 2*math.pi*frequency
    magnetic = omega*abs(mutual_l)*abs(amps)
    # |jωCm / (1/R + jωCv)| times source RMS voltage.
    electric = omega*mutual_c*abs(volts)/math.hypot(1/load, omega*cv)
    return dict(magnetic=magnetic, electric=electric, mutual_l=mutual_l,
                mutual_c=mutual_c, distance=nearest)


def screen(selection, h, er, frequency, amps, volts, load, limit=100):
    """Rank nearby same-side signal chains. No physical plane is inferred."""
    names = selection["layers"]
    source_index = names.index(selection["layer"])
    direction = 1 if source_index <= (len(names)-1)/2 else -1
    weighted = [(i["width"], math.dist(*i["points"])) for i in selection["context"]
                if i.get("modeled") and i["kind"] == "track" and len(i["points"]) == 2]
    width = (sum(w*l for w, l in weighted)/sum(l for _, l in weighted)
             if weighted and sum(l for _, l in weighted) else selection["track_width"])
    source = dict(points=selection["route_points"], width=width)
    routes = victim_routes(selection)
    ssegs = _segments(source["points"])
    candidates = []
    for route in routes:
        if route["layer"] not in names:
            continue
        dz = (names.index(route["layer"])-source_index)*direction * selection["thickness"]/max(1, len(names)-1)
        if dz >= h:
            continue
        # Bounding boxes avoid expensive distance tests on remote routes.
        pts = route["points"]
        sp = source["points"]
        gapx = max(0, min(p[0] for p in pts)-max(p[0] for p in sp),
                   min(p[0] for p in sp)-max(p[0] for p in pts))
        gapy = max(0, min(p[1] for p in pts)-max(p[1] for p in sp),
                   min(p[1] for p in sp)-max(p[1] for p in pts))
        radius = max(5, 10*h)
        if math.hypot(gapx, gapy) > radius:
            continue
        distance = min(_distance(a, b, c, d) for a, b in ssegs for c, d in _segments(pts))
        if distance <= radius:
            candidates.append((distance, dz, route))
    candidates.sort(key=lambda x: x[0])
    results = []
    for _, dz, route in candidates[:limit]:
        values = estimate_pair(source, route, h, er, frequency, amps, volts, load, dz)
        results.append(dict(route=route, **values))
    results.sort(key=lambda r: max(r["magnetic"], r["electric"]), reverse=True)
    return results, max(0, len(candidates)-limit)
