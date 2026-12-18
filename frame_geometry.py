"""Section geometry for Frame Load Analyzer. All distances in inches.

Section plane is (z, y). I is integral((y-yc)^2 dA), about the
horizontal centroidal bending axis (the user's section Ixx).
Curves are polygonized with a documented, configurable angular resolution.
"""
from __future__ import annotations
from dataclasses import dataclass
from functools import lru_cache
import json, math
import numpy as np
from shapely.geometry import Polygon, MultiPolygon, GeometryCollection, Point, box, LineString
from shapely.ops import unary_union
from shapely.affinity import translate, rotate, scale
from shapely.geometry.polygon import orient

class ModelError(ValueError):
    pass

@dataclass(frozen=True)
class Section:
    A: float
    yc: float
    zc: float
    I: float
    Iyy: float
    Izy: float
    ymin: float
    ymax: float
    zmin: float
    zmax: float
    As: float = 0.
    Asz: float = 0.
    @property
    def ctop(self): return self.ymax-self.yc
    @property
    def cbottom(self): return self.yc-self.ymin
    @property
    def Stop(self): return self.I/max(self.ctop,1e-14)
    @property
    def Sbottom(self): return self.I/max(self.cbottom,1e-14)
    @property
    def S(self): return min(self.Stop,self.Sbottom)
    def data(self):
        return {**self.__dict__,'ctop':self.ctop,'cbottom':self.cbottom,
                'Stop':self.Stop,'Sbottom':self.Sbottom,'S':self.S}

def polygons(g):
    if isinstance(g, Polygon): return [g]
    if hasattr(g,'geoms'):
        return [p for a in g.geoms for p in polygons(a)]
    return []

@lru_cache(maxsize=2048)
def vertical_bearing_gap(lower,upper):
    """Downward travel of upper before it touches actual lower material.

    Each depth slice can contain several intervals, including the two walls
    of a closed tube. Test facing intervals instead of the section envelopes.
    Call with reversed arguments as well to detect an enclosing ceiling.
    """
    z0=max(lower.bounds[0],upper.bounds[0]);z1=min(lower.bounds[2],upper.bounds[2])
    if z1-z0<=1e-9:return None
    levels={z0,z1}
    for region in [lower,upper]:
        for p in polygons(region):
            for ring in [p.exterior,*p.interiors]:levels.update(z for z,y in ring.coords if z0<z<z1)
    levels=sorted(levels);probes=[]
    for a,b in zip(levels[:-1],levels[1:]):
        h=b-a
        if h>1e-10:
            eps=min(h*1e-8,1e-9)
            probes.extend([a+eps,(a+b)/2,b-eps])
    y0=min(lower.bounds[1],upper.bounds[1])-1;y1=max(lower.bounds[3],upper.bounds[3])+1
    gaps=[]
    for z in probes:
        line=LineString([(z,y0),(z,y1)]);a=lower.intersection(line);b=upper.intersection(line)
        def intervals(region):
            if region.is_empty:return []
            if hasattr(region,'geoms'):
                return [v for child in region.geoms for v in intervals(child)]
            if region.length<=1e-12:return []
            return [(region.bounds[1],region.bounds[3])]
        for bottom,top in intervals(a):
            for upbottom,uptop in intervals(b):
                if top<=upbottom+1e-8:gaps.append(upbottom-top)
    return max(0.,min(gaps)) if gaps else None

def ring_integrals(coords):
    a=np.asarray(coords,dtype=float)
    x,y=a[:-1,0],a[:-1,1];xx,yy=a[1:,0],a[1:,1]
    cross=x*yy-xx*y
    return np.array([cross.sum()/2,((x+xx)*cross).sum()/6,
        ((y+yy)*cross).sum()/6,((y*y+y*yy+yy*yy)*cross).sum()/12,
        ((x*x+x*xx+xx*xx)*cross).sum()/12,
        ((2*x*y+x*yy+xx*y+2*xx*yy)*cross).sum()/24])

@lru_cache(maxsize=2048)
def section_properties(g, with_shear=False, allow_sliver=False):
    # Shapely geometries are immutable/hashable and Section is frozen. Reuse
    # identical material sections at different beam stations and reruns. The
    # exact geometry is the key: no rounding or stiffness approximation.
    if g.is_empty or g.area<=1e-10:
        raise ModelError('A coil cut removes the complete section. Change the beam or coil position/dimensions.')
    if not allow_sliver and len(polygons(g))>1:
        raise ModelError('The section contains disconnected material. Model separate members or provide a connected section with the physical shear connection. This check applies with shear deformation on or off.')
    # Shift first, to avoid cancellation for a small section far from the datum.
    ox,oy=g.centroid.x,g.centroid.y
    local=translate(g,xoff=-ox,yoff=-oy)
    vals=np.zeros(6)
    for pp in polygons(local):
        p=orient(pp,sign=1)
        vals+=ring_integrals(p.exterior.coords)
        for hole in p.interiors: vals+=ring_integrals(hole.coords)
    A,Qz,Qy,I0,J0,P0=vals
    zc,yc=Qz/A,Qy/A
    I=I0-A*yc*yc;Iyy=J0-A*zc*zc;Izy=P0-A*yc*zc
    # Removed slivers can have a valid area but effectively zero own inertia.
    # They are allowed only for subtraction arithmetic in the worksheet; an
    # actual remaining beam section always retains the positive-I guard.
    if not np.isfinite(I) or I < -1e-12 or (I<=1e-12 and not allow_sliver):
        raise ModelError('The section has zero/invalid bending inertia.')
    I=max(0.,I)
    z0,y0,z1,y1=g.bounds
    s=Section(float(A),float(yc+oy),float(zc+ox),float(I),float(Iyy),float(Izy),y0,y1,z0,z1)
    if with_shear:
        av=effective_shear_area(g,s)
        s=Section(**{**s.__dict__,'As':av})
    return s

def effective_shear_area(g,s):
    """Jourawski energy estimate: As=I²/integral(Q(y)²/b(y) dy).

    Horizontal shear is treated as uniform over the material width b(y).
    This is an approximation for open/thin-walled/built-up sections.
    """
    levels=[s.ymin,s.ymax]
    for p in polygons(g):
        levels.extend(y for _,y in p.exterior.coords)
        for h in p.interiors:levels.extend(y for _,y in h.coords)
    # Each interval has a consistent polygon topology. Three Gauss points
    # exactly recover 5/6*A for a solid rectangle.
    levels=np.unique(np.round(np.r_[levels,np.linspace(s.ymin,s.ymax,13)],10))
    roots,weights=np.polynomial.legendre.leggauss(3)
    integ=0.;margin=max(s.zmax-s.zmin,1.)
    for lo,hi in zip(levels[:-1],levels[1:]):
        if hi-lo<1e-11:continue
        for t,w in zip(roots,weights):
            y=(lo+hi)/2+t*(hi-lo)/2
            width=g.intersection(LineString([(s.zmin-margin,y),(s.zmax+margin,y)])).length
            above=g.intersection(box(s.zmin-margin,y,s.zmax+margin,s.ymax+margin))
            Q=above.area*(above.centroid.y-s.yc) if not above.is_empty else 0.
            if width<1e-12:
                if abs(Q)>1e-8:
                    raise ModelError('A cut leaves disconnected material above/below a gap. This section needs a local shell/solid model.')
                continue
            integ+=(hi-lo)/2*w*Q*Q/width
    if integ<=0:raise ModelError('Could not determine the section shear area.')
    return float(min(s.A,s.I*s.I/integ))

def arc_points(center,r,a0,a1,n=128):
    count=max(3,int(abs(a1-a0)/(2*math.pi)*n)+1)
    ts=np.linspace(a0,a1,count)
    return [(center[0]+r*math.cos(t),center[1]+r*math.sin(t)) for t in ts]

def edge_arc(a,b,r,clockwise=False,large=False,n=128):
    a=np.array(a,float);b=np.array(b,float);d=np.linalg.norm(b-a)
    if d<1e-10 or not math.isfinite(r) or r<=0:
        raise ModelError('An arc needs a positive radius and two distinct endpoints.')
    if r<d/2-1e-9:raise ModelError('Arc radius must be at least half its chord length.')
    mid=(a+b)/2;perp=np.array([-(b-a)[1],(b-a)[0]])/d
    off=math.sqrt(max(0,r*r-d*d/4))
    for c in [mid+perp*off,mid-perp*off]:
        t0=math.atan2(a[1]-c[1],a[0]-c[0]);t1=math.atan2(b[1]-c[1],b[0]-c[0])
        dt=(t1-t0)%(2*math.pi)
        if clockwise:dt=dt-2*math.pi
        if (abs(dt)>math.pi+1e-8)==bool(large) or abs(abs(dt)-math.pi)<1e-8:
            return arc_points(c,r,t0,t0+dt,n)[1:]
    raise ModelError('Could not construct this arc.')

def shape_polygon(shape,resolution=128):
    typ=shape.get('type','polygon')
    if typ=='rectangle':
        x,y,w,h=[float(shape.get(k,0)) for k in ['x','y','w','h']]
        if min(w,h)<=0:raise ModelError('Rectangle width and height must be positive.')
        rr=float(shape.get('radius',0))
        if not 0<=rr<=min(w,h)/2:
            raise ModelError('A rectangle fillet must be between zero and half the shorter side.')
        g=box(x,y,x+w,y+h) if rr==0 else box(x+rr,y+rr,x+w-rr,y+h-rr).buffer(rr,quad_segs=max(8,resolution//4))
    elif typ=='circle':
        r=float(shape.get('r',0))
        if r<=0:raise ModelError('Circle radius must be positive.')
        g=Point(float(shape.get('x',0)),float(shape.get('y',0))).buffer(r,quad_segs=max(12,resolution//4))
    elif typ=='arc':
        r=float(shape.get('r',0));a0=math.radians(float(shape.get('a0',0)));a1=math.radians(float(shape.get('a1',90)))
        if r<=0 or abs(a1-a0)<1e-8:raise ModelError('Arc needs a positive radius and a nonzero angle.')
        c=(float(shape.get('x',0)),float(shape.get('y',0)))
        pts=arc_points(c,r,a0,a1,resolution)
        if shape.get('close','sector')=='sector':pts=[c]+pts
        g=Polygon(pts)
    elif typ=='polygon':
        pp=shape.get('points',[])
        if len(pp)<3:raise ModelError('Close the outline with at least three vertices.')
        pts=[];arcs=shape.get('arcs',{})
        valid_indices={str(i) for i in range(len(pp))}
        if not isinstance(arcs,dict) or any(key not in valid_indices
                                             or not isinstance(arc,dict) or 'r' not in arc
                                             for key,arc in arcs.items()):
            raise ModelError('A curved edge is missing its radius or refers to a nonexistent polygon edge.')
        for i,a in enumerate(pp):
            p=(float(a[0]),float(a[1]));pts.append(p)
            arc=arcs.get(str(i))
            if arc:
                b=pp[(i+1)%len(pp)]
                # The next vertex supplies the exact endpoint. A second, nearly
                # identical one can create a tiny self-intersection after rotation.
                pts.extend(edge_arc(p,b,float(arc['r']),arc.get('clockwise',False),arc.get('large',False),resolution)[:-1])
        g=Polygon(pts)
    else:raise ModelError('Unknown drawing shape: '+str(typ))
    if not g.is_valid:raise ModelError('A custom outline crosses itself or contains an invalid hole. Edit the drawing.')
    center=((g.bounds[0]+g.bounds[2])/2,(g.bounds[1]+g.bounds[3])/2)
    if shape.get('mirror',False):g=scale(g,xfact=-1,yfact=1,origin=center)
    if abs(float(shape.get('rotation',0)))>1e-12:
        g=rotate(g,float(shape['rotation']),origin=center)
    return g

def drawing_geometry(shapes,resolution=128):
    g=GeometryCollection()
    for s in shapes:
        pp=shape_polygon(s,resolution)
        g=g.difference(pp) if s.get('op','add')=='subtract' else g.union(pp)
    if g.is_empty:raise ModelError('Draw at least one closed material region.')
    if not g.is_valid:raise ModelError('The section drawing is not valid.')
    return g

@lru_cache(maxsize=2048)
def _profile_cached(spec_json,resolution):
    c=json.loads(spec_json);typ=c.get('shape','Angle')
    if typ=='Custom draw':
        g=drawing_geometry(c.get('drawing',[]),resolution)
    else:
        h=float(c.get('h',3));w=float(c.get('w',3));t=1. if typ=='Flat bar' else float(c.get('t',.375))
        if min(h,w,t)<=0:raise ModelError('Section dimensions must be positive.')
        if typ=='Angle':
            if t>=min(h,w):raise ModelError('Angle thickness must be smaller than height and width.')
            g=unary_union([box(0,0,w,t),box(0,t,t,h)])
        elif typ=='C-channel':
            if 2*t>=h or t>=w:raise ModelError('Channel needs height > 2t and width > t.')
            g=unary_union([box(0,0,w,t),box(0,h-t,w,h),box(0,t,t,h-t)])
        elif typ=='HSS':
            if 2*t>=min(h,w):raise ModelError('HSS wall must leave a positive inside width and height.')
            g=box(0,0,w,h).difference(box(t,t,w-t,h-t))
        elif typ=='Flat bar':g=box(0,0,w,h)
        else:raise ModelError('Unknown section type '+typ)
    if c.get('flip_y',False):g=scale(g,1,-1,origin=(0,0))
    if c.get('flip_z',False):g=scale(g,-1,1,origin=(0,0))
    if c.get('rotation',0):g=rotate(g,float(c['rotation']),origin=(0,0))
    # Normalize to a lower-left component datum before applying offsets.
    g=translate(g,-g.bounds[0],-g.bounds[1])
    return translate(g,float(c.get('dz',0)),float(c.get('dy',0)))

def component_profile(component,resolution=128):
    return _profile_cached(json.dumps(component,sort_keys=True),int(resolution))

def _validate_manual(b,analysis):
    """Necessary physical bounds. They do not certify a realizable outline."""
    p=b['manual'];coupled=analysis.get('coupled_bending',False)
    name=b['name']
    positive=['A','I','ctop','cbottom','As','width']
    if coupled:
        positive+=['Iyy','cleft','cright']
        if analysis.get('timoshenko',True):positive.append('Asz')
    for key in positive:
        value=p.get(key)
        if not isinstance(value,(int,float)) or not math.isfinite(value) or value<=0:
            raise ModelError(f'{name}: manual {key} must be positive and finite.')
    A=p['A'];h=p['ctop']+p['cbottom']
    width=p['cleft']+p['cright'] if coupled else p['width']
    def check(key,limit,reason):
        if p[key]>limit*(1+1e-9):
            raise ModelError(f'{name}: manual {key} exceeds {reason} ({limit:.7g}). Check dimensions and units.')
    check('A',width*h,'the area of the section envelope')
    check('As',A,'the gross area')
    # About its centroid, I/A is the variance of a coordinate bounded by
    # -a and b. Also bound I using the envelope about its own midline.
    def inertia(key,a,b,breadth):
        full=breadth*(a+b)**3/12-A*((a-b)/2)**2
        check(key,min(A*a*b,full),'the inertia possible within the entered envelope')
    inertia('I',p['cbottom'],p['ctop'],width)
    if coupled:
        inertia('Iyy',p['cleft'],p['cright'],h)
        if analysis.get('timoshenko',True):check('Asz',A,'the gross area')
        product=p.get('Izy')
        if not isinstance(product,(int,float)) or not math.isfinite(product) or product**2>=p['I']*p['Iyy']:
            raise ModelError(f'{name}: manual Iyz must satisfy Iyz² < Ixx × Iyy for coupled bending.')

def _pad_profile(q):
    z=q.get('z',0);half=q['depth']/2
    return box(z-half,q['y'],z+half,q['y']+q['height'])

def _spread(values,limit):
    """Bound additional mesh stations while retaining the two extremes."""
    values=sorted(set(values))
    if len(values)<=limit:return values
    return [values[i] for i in np.linspace(0,len(values)-1,limit,dtype=int)]

@lru_cache(maxsize=512)
def _profile_levels(profile):
    """Prioritize shoulders and extrema over intermediate curve chords."""
    corners=set();all_y=set()
    for polygon in polygons(profile):
        for ring in [polygon.exterior,*polygon.interiors]:
            yy=[y for z,y in ring.coords[:-1]]
            all_y.update(yy)
            for i,y in enumerate(yy):
                if (y-yy[i-1])*(y-yy[(i+1)%len(yy)])>=0:
                    corners.add(y)
    return corners,_spread(all_y-corners,16)

class Geometry:
    def __init__(self,model):
        self.model=model;self.beams={b['id']:b for b in model['beams']}
        self.resolution=int(model.get('analysis',{}).get('curve_resolution',128))
        self._profiles={b['id']:[component_profile(c,self.resolution) for c in b['components']]
                        for b in model['beams'] if b.get('section_type')!='Custom properties'}
        self._gcache={};self._scache={}
    def active_components(self,b,x):
        for c,p in zip(b.get('components',[]),self._profiles.get(b['id'],[])):
            start=b['x']+c.get('start',0);end=start+c.get('length',b['length'])
            if start-1e-9<=x<=end+1e-9:
                yield c,translate(p,yoff=b['y'])
    def _cut(self,g,x):
        for coil in self.model.get('coils',[]):
            dx=x-coil['x'];r=coil['r']
            if abs(dx)<r and not g.is_empty:
                dy=math.sqrt(max(0,r*r-dx*dx));yc=coil['y']
                z0,y0,z1,y1=g.bounds
                if yc+dy>y0 and yc-dy<y1:
                    g=g.difference(box(z0-1,yc-dy,z1+1,yc+dy))
        return g
    def _cut_stations(self,profile,start,end,include_chords):
        """Longitudinal stations at which a circular cut crosses a profile vertex."""
        corners,chords=_profile_levels(profile)
        y0,y1=profile.bounds[1::2]
        for coil in self.model.get('coils',[]):
            xc,yc,r=coil['x'],coil['y'],coil['r']
            if xc+r<=start or xc-r>=end or yc+r<=y0 or yc-r>=y1:continue
            if include_chords:
                # A thin residual ligament can concentrate flexibility within
                # one coarse element even with no internal flange transitions.
                closest=max(start-xc,xc-end,0.)
                dy=math.sqrt(max(0,r*r-closest*closest))
                if min(y1,yc+dy)-max(y0,yc-dy)>.8*(y1-y0):
                    for k in (-.75,-.5,-.25,.25,.5,.75):
                        x=xc+k*r;depth=r*math.sqrt(1-k*k)
                        if start<x<end and yc+depth>y0 and yc-depth<y1:
                            yield x,False,True
            for levels in (corners,chords) if include_chords else (corners,):
                for y in levels:
                    d=y-yc
                    if abs(d)>=r:continue
                    h=math.sqrt(max(0,r*r-d*d))
                    for x in [xc-h,xc+h]:
                        if start<x<end:
                            yield x,y in (y0,y1),levels is corners

    def validate_continuity(self):
        """Check material paths independently of the chosen mesh.

        At an extent transition the section exactly at x includes pieces on
        both sides. Instead, intersect the *two* one-sided faces at that x.
        A butt joint needs common area. A longitudinal seam needs a common
        edge throughout its overlap. Neither check establishes weld strength.
        """
        for bid,b in self.beams.items():
            if b.get('section_type')=='Custom properties':
                _validate_manual(b,self.model.get('analysis',{}))
                continue
            name=b['name'];start=b['x'];end=start+b['length']
            parts=[];pads=[];ends={start,end}
            for i,(c,p) in enumerate(zip(b['components'],self._profiles[bid]),1):
                a=start+c.get('start',0);z=a+c.get('length',b['length'])
                parts.append((a,z,translate(p,yoff=b['y']),f'component {i}'))
                ends.update([a,z])
            for q in self.model.get('blocks',[]):
                if q['beam']!=bid:continue
                a=q['x']-q['length']/2;z=q['x']+q['length']/2
                pads.append((a,z,_pad_profile(q),q['name']))
                ends.update([a,z])
            ends=sorted(x for x in ends if start<=x<=end)
            previous=None
            for left,right in zip(ends,ends[1:]):
                if right-left<1e-10:continue
                xmid=(left+right)/2
                active=[(p,k) for a,z,p,k in parts if a<xmid<z]
                blocks=[(p,k) for a,z,p,k in pads if a<xmid<z]
                if not active:
                    raise ModelError(f'{name}: disconnected beam. No component spans x={left:g} to {right:g} in.')
                all_parts=active+blocks
                for i,(p,label) in enumerate(all_parts):
                    for other,other_label in all_parts[:i]:
                        if p.intersection(other).area>1e-10:
                            raise ModelError(f'{name}: {label} overlaps {other_label} at x={xmid:g} in. Check component offsets and block positions.')
                gross=unary_union([p for p,k in active])
                if len(polygons(gross))!=1:
                    raise ModelError(f'{name}: disconnected components at x={xmid:g} in. Provide a shared face or model separate members.')
                # Check sections between topology changes too. A block can
                # touch at its centre and detach over part of its length.
                cut=b.get('auto_cut',True)
                boundaries={left,right}
                if cut:
                    boundaries.update(x for x,_,_ in self._cut_stations(gross,left,right,False))
                    boundaries.update(q['x'] for q in self.model.get('coils',[]) if left<q['x']<right)
                edges=sorted(boundaries)
                probes=[left,right]+[(a+z)/2 for a,z in zip(edges,edges[1:]) if z-a>1e-10]
                probes.extend(q['x'] for q in self.model.get('coils',[]) if cut and left<q['x']<right)
                for x in probes:
                    net=self._cut(gross,x) if cut else gross
                    if net.area<=1e-10 or len(polygons(net))!=1:
                        raise ModelError(f'{name}: a disconnected or completely removed section occurs at x={x:g} in. Check the coil cuts and component extents.')
                    for pad,label in blocks:
                        if net.intersection(pad).length<=1e-9:
                            raise ModelError(f'{name}: {label} is disconnected at x={x:g} in. A welded block needs a shared face with the parent along its length.')
                    if x==left and previous is not None and previous.intersection(net).area<=1e-10:
                        raise ModelError(f'{name}: disconnected across x={x:g} in. The two end faces have no common material area. Check component extents and offsets.')
                    if x==right:previous=net
    def section(self,bid,x,cut=True,blocks=True):
        b=self.beams[bid]
        if b.get('section_type')=='Custom properties':raise ModelError('Manual section has no geometric outline.')
        key=(bid,round(float(x),10),cut,blocks)
        if key in self._gcache:return self._gcache[key]
        pieces=[p for c,p in self.active_components(b,x)]
        if not pieces:raise ModelError(f"{b['name']}: no material at x={x:g}. Component lengths must cover the beam.")
        g=unary_union(pieces)
        if cut and b.get('auto_cut',True):g=self._cut(g,x)
        if blocks:
            pads=[]
            for q in self.model.get('blocks',[]):
                if q['beam']==bid and abs(x-q['x'])<=q['length']/2+1e-9:
                    pads.append(_pad_profile(q))
            if pads:g=unary_union([g,*pads])
        self._gcache[key]=g
        return g
    def props(self,bid,x,shear=False,coupled=False):
        key=(bid,round(float(x),10),bool(shear),bool(coupled))
        if key in self._scache:return self._scache[key]
        b=self.beams[bid]
        if b.get('section_type')=='Custom properties':
            p=b['manual'];h=p['ctop']+p['cbottom'];yc=b['y']+p['cbottom']
            s=Section(p['A'],yc,0.,p['I'],p.get('Iyy') or p['I'],p.get('Izy') or 0.,b['y'],b['y']+h,
                      -(p.get('cleft') or p.get('width',1)/2),p.get('cright') or p.get('width',1)/2,
                      p.get('As',p['A']*5/6),p.get('Asz') or 0.)
        else:
            outline=self.section(bid,x)
            s=section_properties(outline,shear)
            if coupled and shear:
                lateral=section_properties(rotate(outline,90,origin=(s.zc,s.yc)),True)
                s=Section(**{**s.__dict__,'Asz':lateral.As})
        if coupled and (s.Iyy<=0 or s.I*s.Iyy-s.Izy**2<=max(s.I*s.Iyy,1.)*1e-13):
            raise ModelError('The section inertia matrix is invalid for coupled bending. Check Ixx, Iyy and Iyz.')
        self._scache[key]=s
        return s
    def bounds(self,bid,x=None,cut=False):
        b=self.beams[bid]
        if b.get('section_type')=='Custom properties':
            p=b['manual']
            left=p.get('cleft') or p.get('width',1)/2;right=p.get('cright') or p.get('width',1)/2
            return (-left,b['y'],right,b['y']+p['ctop']+p['cbottom'])
        if x is None:
            ps=[translate(g,yoff=b['y']) for g in self._profiles[bid]]
            return unary_union(ps).bounds
        return self.section(bid,x,cut=cut).bounds
    def levels_at(self,bid,x):
        g=self.section(bid,x) if self.beams[bid].get('section_type')!='Custom properties' else None
        if g is None:
            s=self.props(bid,x);return [(s.ymin,s.ymax)]
        return [(p.bounds[1],p.bounds[3]) for p in polygons(g) if p.area>1e-10]
    def top_seat(self,bid,x,diameter=0.):
        b=self.beams[bid]
        if b.get('section_type')=='Custom properties':return self.props(bid,x).ymax
        g=self.section(bid,x);edges=[]
        for pp in polygons(g):
            p=orient(pp,sign=1)
            coords=list(p.exterior.coords)
            for a,c in zip(coords[:-1],coords[1:]):
                if abs(a[1]-c[1])<1e-8 and a[0]-c[0]>=max(diameter,1e-8):edges.append(a[1])
        return max(edges) if edges else g.bounds[3]
    def critical_x(self):
        xs=[];corners=set();chords=set()
        for b in self.model['beams']:
            xs.extend([b['x'],b['x']+b['length']])
            if b.get('section_type')!='Custom properties':
                for c,p in zip(b['components'],self._profiles[b['id']]):
                    start=b['x']+c.get('start',0);end=start+c.get('length',b['length'])
                    xs.extend([start,end])
                    if not b.get('auto_cut',True):continue
                    profile=translate(p,yoff=b['y'])
                    for x,outer,corner in self._cut_stations(profile,start,end,True):
                        if outer:xs.append(x)
                        elif corner:corners.add(x)
                        else:chords.add(x)
        # Keep outer faces, loads, ties and attachments unconditionally.
        # Bound only extra cut refinement across the whole model.
        inner=_spread(corners,512)
        xs.extend(inner)
        xs.extend(_spread(chords-corners,512-len(inner)))
        for c in self.model.get('coils',[]):xs.extend([c['x']-c['r'],c['x'],c['x']+c['r']])
        for q in self.model.get('blocks',[]):xs.extend([q['x']-q['length']/2,q['x'],q['x']+q['length']/2])
        for kind in ['rods','pins','loads']:
            for q in self.model.get(kind,[]):
                xs.append(q['x'])
                if kind=='loads' and q.get('kind')=='Uniform':xs.append(q['end'])
        analysis=self.model.get('analysis',{})
        if analysis.get('coupled_bending') and not analysis.get('free_lateral',True):
            xs.extend(q['x'] for q in analysis.get('lateral_constraints',[]))
        return xs
