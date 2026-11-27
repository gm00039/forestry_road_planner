"""Integrate signed DEM-to-prism depths over offset strips along a circular turn."""
from math import ceil, cos, radians, sin
from qgis.core import QgsPointXY


def prism_volumes(site, height, width, cut_ratio, fill_ratio, reach):
    turn = site.turn
    if width/2 >= turn.radius or abs(turn.sweep)>180:
        return None, None, "Prism overlap requires review"
    cut = fill = 0.0
    sign = 1 if turn.sweep>0 else -1
    breaks = (0, turn.tangent, turn.tangent+turn.arc_length, turn.length)
    for part,(first,last) in enumerate(zip(breaks,breaks[1:])):
        count = ceil((last-first)/1.0)
        if not count:
            continue
        ds = (last-first)/count
        for i in range(count):
            s = first+(i+.5)*ds
            p = turn.point(s)
            angle = radians(turn.bearing)+sign*min(max(s-turn.tangent,0),turn.arc_length)/turn.radius
            design = site.design(s)
            for side in (-1,1):
                nx, ny = side*cos(angle), -side*sin(angle)
                curvature = sign*side/turn.radius if part==1 else 0
                edge = width/2
                steps = ceil(edge)
                x = 0.
                depth = height(p)
                if depth is None:
                    return None,None,"Missing DEM"
                depth -= design
                batter = None
                for j in range(1,steps+ceil(reach)+1):
                    u = edge*j/steps if j<=steps else edge+min(j-steps,reach)
                    ground = height(QgsPointXY(p.x()+nx*u,p.y()+ny*u))
                    if ground is None:
                        return None,None,"Missing DEM"
                    d = ground-design
                    if j>steps:
                        d -= (u-edge)*batter
                    # Stop the batter at the first intersection with natural ground.
                    daylight = j>steps and d*depth<=0
                    if daylight:
                        u = x+(u-x)*depth/(depth-d)
                        d = 0.
                    if side==sign and u>=turn.radius:
                        return None,None,"Prism overlaps inside bend"
                    pieces = [(x,depth),(u,d)]
                    if depth*d<0:
                        pieces.insert(1,(x+(u-x)*depth/(depth-d),0.))
                    for (a,da),(b,db) in zip(pieces,pieces[1:]):
                        mid = (a+b)/2
                        # Simpson integration of linear depth times the curved strip width.
                        v = ds*(b-a)/6*(da*(1-curvature*a)+
                            2*(da+db)*(1-curvature*mid)+db*(1-curvature*b))
                        cut += max(v,0)
                        fill += max(-v,0)
                    if daylight or (j==steps and abs(d)<1e-8):
                        break
                    if j==steps:
                        batter = 1/cut_ratio if d>0 else -1/fill_ratio
                    x,depth = u,d
                else:
                    return None,None,"Batter exceeds search reach"
    return cut,fill,"Complete"
