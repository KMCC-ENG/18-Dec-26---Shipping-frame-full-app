"""Variable-section beam/contact analysis, inches / lbf / psi.

Planar bending or coupled vertical/lateral elastic bending. Coils are rigid vertical spacers.
Coil/member and member/member contacts carry compression; rods are finite-EA/L,
zero-preload, tension-only links. Small deflections; no chain-angle or tilt solve.
The formulation returns nominal beam stresses, not notch/weld/lug local peaks.
"""
from __future__ import annotations
from dataclasses import dataclass,field
import copy,math
import numpy as np
from scipy import sparse
from scipy.optimize import minimize_scalar, brentq
from shapely.geometry import Point,box
from frame_geometry import Geometry,ModelError,polygons,vertical_bearing_gap
from frame_models import incomplete_inputs
from frame_equilibrium import element_maps, solve_mixed
from frame_contact_checks import validate_contact_geometry, validate_contact_solution

GROOT,GWEIGHT=np.polynomial.legendre.leggauss(4)

def thread_area(d,tpi):
    if d<=0 or tpi<=0 or d-.9743/tpi<=0:raise ModelError('Rod diameter/thread pitch gives an invalid tensile area.')
    return math.pi/4*(d-.9743/tpi)**2

def element_flexibility(L,E,G,points,As_enabled=True,q=0.):
    """Integrated force-based Timoshenko element. points=(w,s,Section).

    End-force equilibrium and integrated curvature/shear compatibility provide
    both stiffness and a consistent distributed-load vector for variable EI/GA.
    q is the element's mean signed distributed load, positive upward.
    """
    J=np.array([sum(w*x**n/(E*s.I) for w,x,s in points) for n in range(4)])
    H=np.array([sum(w*x**n/(G*s.As) for w,x,s in points) for n in range(2)]) if As_enabled else np.zeros(2)
    C=np.array([[J[1],-J[0]],[L*J[1]-J[2]-H[0],-L*J[0]+J[1]]])
    D=np.array([[0,-1,0,1],[-1,-L,1,0]],float)
    T=np.array([[1,0],[0,1],[-1,0],[L,-1]],float)
    pD=np.linalg.solve(C,D)
    K=T@pD;K=(K+K.T)/2
    e0=np.array([q*J[2]/2,q*(L*J[2]-J[3])/2-q*H[1]])
    p0=np.linalg.solve(C,-e0)
    rq=T@p0+np.array([0,0,-q*L,q*L*L/2])
    return K,-rq,J,H


def bending_compliance(section,E):
    inertia=np.array([[section.I,section.Izy],[section.Izy,section.Iyy]],float)
    return np.linalg.inv(inertia)/E


def coupled_element_flexibility(L,E,G,points,shear=True,q=0.):
    """Force-based two-plane beam with the full centroidal inertia tensor.

    Nodal order is v, theta, w, psi. The lateral moment is work-conjugate
    to positive lateral slope, so curvature and stress use the same tensor.
    Shear uses independent directional energy-area approximations.
    """
    J=np.zeros((4,2,2));H=np.zeros((2,2,2))
    for weight,x,section in points:
        compliance=bending_compliance(section,E)
        for n in range(4):J[n]+=weight*x**n*compliance
        if shear:
            for n in range(2):H[n]+=weight*x**n*np.diag([1/(G*section.As),1/(G*section.Asz)])
    C=np.zeros((4,4));D=np.zeros((4,8));T=np.zeros((8,4))
    indices=[[0,1,4,5],[2,3,6,7]]
    d=np.array([[0,-1,0,1],[-1,-L,1,0]],float)
    t=np.array([[1,0],[0,1],[-1,0],[L,-1]],float)
    for i in range(2):
        D[np.ix_([2*i,2*i+1],indices[i])]=d
        T[np.ix_(indices[i],[2*i,2*i+1])]=t
        for j in range(2):
            C[2*i:2*i+2,2*j:2*j+2]=[
                [J[1,i,j],-J[0,i,j]],
                [L*J[1,i,j]-J[2,i,j]-H[0,i,j],-L*J[0,i,j]+J[1,i,j]]]
    K=T@np.linalg.solve(C,D);K=(K+K.T)/2
    e0=np.array([q*J[2,0,0]/2,q*(L*J[2,0,0]-J[3,0,0])/2-q*H[1,0,0],
                 q*J[2,1,0]/2,q*(L*J[2,1,0]-J[3,1,0])/2-q*H[1,1,0]])
    rq=T@np.linalg.solve(C,-e0)
    rq[4]-=q*L;rq[5]+=q*L*L/2
    return K,-rq,J,H

@dataclass
class Element:
    beam: str
    x0: float
    x1: float
    dofs: np.ndarray
    K: np.ndarray
    f: np.ndarray
    q: float
    points: list
    coupled: bool=False
    maps: object=None
    end_force: object=None
    @property
    def L(self):return self.x1-self.x0
    def end_forces(self,u):
        """Retain mixed-solve actions to avoid cancellation across short elements."""
        if self.end_force is not None:
            return self.end_force
        return self.K@u[self.dofs]-self.f

@dataclass
class Solution:
    model: dict
    geometry: Geometry
    beam_nodes: dict
    elements: list
    u: np.ndarray
    forces: list
    reactions: list
    beam_results: dict
    weights: list
    loads: list
    coils: list
    rods: list
    checks: dict
    iterations: list
    K: object
    B: object
    f: np.ndarray
    warnings: list
    lateral_reactions: list=field(default_factory=list)


def validate_model(model,geometry=None):
    missing=incomplete_inputs(model)
    if missing:raise ModelError('Complete the required inputs. '+ ' '.join(missing[:8]))
    g=geometry or Geometry(model);bs=g.beams;ids=list(bs)
    if not bs:raise ModelError('Add at least one beam layer.')
    if len(bs)!=len(model['beams']):raise ModelError('Beam IDs must be unique.')
    for name in ['frame','rod']:
        a=model['materials'][name]
        for k in ['E','density','Fy','Fu']:
            if not math.isfinite(float(a[k])) or a[k]<=0:raise ModelError(f'{name} material: {k} must be positive.')
        if not -.9<a['nu']<.49:raise ModelError('Poisson ratio must be between -0.9 and 0.49.')
    for b in bs.values():
        if b['length']<=0:raise ModelError(b['name']+': length must be positive.')
        if b.get('section_type')=='Custom properties':
            p=b['manual']
            if any(p[k]<=0 for k in ['A','I','ctop','cbottom','As']):raise ModelError('Manual section properties must be positive.')
            if b.get('auto_cut',False):raise ModelError('Automatic cutouts require section geometry. Use Custom draw instead of properties alone.')
        else:
            for c in b['components']:
                if c.get('length',b['length'])<=0 or c.get('start',0)<0 or c.get('start',0)+c.get('length',b['length'])>b['length']+1e-8:
                    raise ModelError(b['name']+': component start/length must lie inside the beam length.')
    for c in model['coils']:
        if c['r']<=0 or c.get('share',1)<0:raise ModelError('Coil radius must be positive; its weight share cannot be negative.')
    for i,a in enumerate(model['coils']):
        for b in model['coils'][i+1:]:
            if math.hypot(a['x']-b['x'],a['y']-b['y'])<a['r']+b['r']-1e-7:
                raise ModelError(f"{a['name']} and {b['name']} overlap. Move or resize a coil.")
    for p in model['pins']:
        if p['beam'] not in bs:raise ModelError('A lifting point refers to a removed beam.')
        b=bs[p['beam']]
        if not b['x']-1e-8<=p['x']<=b['x']+b['length']+1e-8:raise ModelError('A lifting point lies outside its beam.')
        if p.get('diameter',.75)<=0:raise ModelError('Lifting-hole display diameter must be positive.')
    if len(model['pins'])<2:raise ModelError('Add at least two lifting points to the selected beams.')
    if len({(p['beam'],round(p['x'],9)) for p in model['pins']})!=len(model['pins']):raise ModelError('Duplicate lifting points are not allowed.')
    if max(p['x'] for p in model['pins'])-min(p['x'] for p in model['pins'])<1e-6:raise ModelError('Lifting points must span two different horizontal positions.')
    for r in model['rods']:
        if r['weld'] not in bs or r['nut'] not in bs or r['weld']==r['nut']:raise ModelError('Each rod must connect two different active beams.')
        thread_area(r['diameter'],r['tpi'])
        if model['materials']['rod'].get('name')=='ASTM A193 B7' and r['diameter']>2.5:
            raise ModelError('The B7 preset strengths apply up to 2.5 in diameter. Use Custom material and the applicable size-dependent properties for a larger rod.')
        for key in ['weld','nut']:
            b=bs[r[key]]
            if not b['x']-1e-8<=r['x']<=b['x']+b['length']+1e-8:raise ModelError(r['name']+': position is outside an attachment beam.')
    for q in model['blocks']:
        if q['beam'] not in bs:raise ModelError('A block refers to a removed beam.')
        if min(q['height'],q['depth'],q['length'])<=0:raise ModelError('Block dimensions must be positive.')
        b=bs[q['beam']]
        if q['x']-q['length']/2<b['x']-1e-8 or q['x']+q['length']/2>b['x']+b['length']+1e-8:raise ModelError('A block extends beyond its parent beam.')
        if b.get('section_type')=='Custom properties':raise ModelError('Blocks require a geometric section. Use Custom draw for their parent beam.')
        block=box(q.get('z',0)-q['depth']/2,q['y'],q.get('z',0)+q['depth']/2,q['y']+q['height'])
        parent=g.section(q['beam'],q['x'],blocks=False)
        if parent.distance(block)>1e-7:raise ModelError(q['name']+': the block does not touch its parent section. Adjust its height/offset.')
        rect=box(q['x']-q['length']/2,q['y'],q['x']+q['length']/2,q['y']+q['height'])
        for c in model['coils']:
            if rect.intersection(Point(c['x'],c['y']).buffer(c['r'],quad_segs=64)).area>1e-7:
                raise ModelError(q['name']+': rectangular block overlaps '+c['name']+'. Set its face tangent to the coil. Blocks are contact pads and are not automatically cut.')
    lo=model['loading']
    if lo['coil_weight']<0 or lo['frames']<1 or (not lo['equal_frames'] and not 0<=lo['frame_share']<=1) or lo['factor']<=0:raise ModelError('Weight must be nonnegative, frame count >=1, frame share 0–1, and load multiplier positive.')
    if lo['coil_weight']>0 and (not model['coils'] or sum(c.get('share',1) for c in model['coils'])<=0):raise ModelError('Add coils with positive weight shares before applying total coil weight.')
    for q in model.get('loads',[]):
        if q.get('kind') not in ('Point','Uniform'):
            raise ModelError('Select Point or Uniform for each additional load.')
        if not all(math.isfinite(q[k]) for k in (['x','value','end'] if q['kind']=='Uniform' else ['x','value'])):
            raise ModelError('Load coordinates and values must be finite.')
        if q['beam'] not in bs:raise ModelError('An additional load refers to a removed beam.')
        b=bs[q['beam']];end=q.get('end',q['x']) if q['kind']=='Uniform' else q['x']
        if q['x']<b['x']-1e-8 or end>b['x']+b['length']+1e-8 or (q['kind']=='Uniform' and end<=q['x']):raise ModelError('An additional load lies outside its beam or has an invalid interval.')
    analysis=model['analysis']
    if analysis.get('coupled_bending'):
        for b in bs.values():
            if b.get('section_type')=='Custom properties':
                p=b['manual']
                if min(p['Iyy'],p['cleft'],p['cright'])<=0 or (analysis['timoshenko'] and p['Asz']<=0):
                    raise ModelError(b['name']+': lateral inertia, fiber distances and shear area must be positive.')
        if not analysis.get('free_lateral',True):
            seen=set()
            for q in analysis.get('lateral_constraints',[]):
                if q['beam'] not in bs:raise ModelError('A lateral constraint refers to a removed beam.')
                b=bs[q['beam']]
                if not b['x']<=q['x']<=b['x']+b['length']:raise ModelError('A lateral constraint lies outside its beam.')
                if q['kind'] not in ['Displacement','Rotation','Displacement and rotation']:raise ModelError('Choose a lateral constraint type.')
                components=['w','psi'] if q['kind']=='Displacement and rotation' else ['w'] if q['kind']=='Displacement' else ['psi']
                for component in components:
                    key=(q['beam'],round(q['x'],9),component)
                    if key in seen:raise ModelError('Duplicate lateral restraints are not allowed.')
                    seen.add(key)
    g.validate_continuity()
    validate_contact_geometry(model,g)
    return g


def mesh_stations(critical, xmin, xmax, count):
    """Keep physical coordinates. Fill each interval without slivers near its ends."""
    span=xmax-xmin
    if not math.isfinite(span) or span<=0:
        raise ModelError('Check beam length and coordinates.')
    tol=max(32*math.ulp(max(abs(xmin),abs(xmax))),1e-12)
    stops=[float(xmin)]
    for x in sorted(float(x) for x in critical if xmin<x<xmax):
        if x-stops[-1]>tol and xmax-x>tol:
            stops.append(x)
    stops.append(float(xmax))
    stations=[stops[0]]
    for left,right in zip(stops,stops[1:]):
        # Subdivide between, never across, load/connection/section boundaries.
        pieces=max(1,math.ceil((right-left)*count/span-1e-10))
        stations.extend(left+(right-left)*(j/pieces) for j in range(1,pieces))
        stations.append(right)
    return np.asarray(stations)


def load_audit(model,weights,rods,vertical,vertical_rot,xd,f,span):
    """Compute each load and its moment independently of the assembled vector."""
    lo=model['loading']
    factor=lo['factor']
    per_frame=lo['coil_weight']*(1/lo['frames'] if lo['equal_frames'] else lo['frame_share'])
    shares=math.fsum(t.get('share',1.) for t in model['coils'])
    # Downward is positive here. Input beam loads use the opposite convention.
    entries=[(-q['value'],q['x'] if q['kind']=='Point' else (q['x']+q['end'])/2)
             for q in model.get('loads',[])]
    if shares:
        entries.extend((per_frame*(c.get('share',1.)/shares),c['x']) for c in model['coils'])
    if lo['self_weight']:
        entries.extend((w['weight'],w['x']) for w in weights+rods)
    origin=float(xd[vertical].min())
    reference=math.fsum(value*factor for value,x in entries)
    first=math.fsum(value*factor*(x-origin) for value,x in entries)
    scale=math.fsum(abs(value*factor) for value,x in entries)
    actual=-math.fsum(f[vertical])
    actual_first=-math.fsum(f[vertical]*(xd[vertical]-origin))-math.fsum(f[vertical_rot])
    error=actual-reference
    delta=actual_first-first
    if not all(math.isfinite(v) for v in [error,delta,scale]) or abs(error)>max(1e-8,scale*1e-10) or abs(delta)>max(1e-8,scale*span*1e-10):
        raise ModelError('Applied loads do not match the entered forces and moments. Results withheld. Check load intervals and coordinates.')
    return dict(input_load_downward=reference,input_load_moment=first+origin*reference,
                load_force_error=error,load_moment_error=delta+origin*error)


def rod_geometry(r,g):
    x=r['x'];d=r['diameter']
    ya=g.top_seat(r['weld'],x,d) if r.get('weld_y') is None else r['weld_y']
    yn=g.top_seat(r['nut'],x,d) if r.get('nut_y') is None else r['nut_y']
    if yn<=ya+1e-6:raise ModelError(r['name']+': the nut seat must be above the welded attachment in this vertical-rod model.')
    L=yn-ya if r.get('auto_length',True) else r['free_length']
    if L<=0:raise ModelError('Rod effective free length must be positive.')
    return ya,yn,L


def assemble(model,elements_per_span=None):
    g=validate_model(model)
    mat=model['materials']['frame'];E=mat['E'];G=E/(2*(1+mat['nu']));analysis=model['analysis']
    count=int(elements_per_span or analysis.get('elements',72))
    coupled=bool(analysis.get('coupled_bending',False));ndpn=4 if coupled else 2
    if count<8 or count>400:raise ModelError('Use 8–400 mesh divisions per longest beam.')
    xmin=min(b['x'] for b in model['beams']);xmax=max(b['x']+b['length'] for b in model['beams']);span=xmax-xmin
    allx=mesh_stations(g.critical_x(),xmin,xmax,count)
    tolerance=max(1e-12,32*math.ulp(max(abs(xmin),abs(xmax))))
    nodes={};n=0
    for b in model['beams']:
        xs=allx[(allx>=b['x']-tolerance)&(allx<=b['x']+b['length']+tolerance)]
        if len(xs)<2 or np.min(np.diff(xs)) < max(1e-9,4*tolerance):
            raise ModelError('Geometry or load stations are too close to resolve. Check coordinates or use a point force for a concentrated load.')
        ids=np.arange(n,n+ndpn*len(xs)).reshape(-1,ndpn);n+=ndpn*len(xs)
        nodes[b['id']]={'x':xs,'dofs':ids}
    coil_dofs={c['id']:n+i for i,c in enumerate(model['coils'])};n+=len(coil_dofs)
    K=sparse.lil_matrix((n,n));f=np.zeros(n);elems=[];weightitems=[];external=[]
    factor=model['loading']['factor'];sw=model['loading']['self_weight']
    def vd(bid,x):
        b=nodes[bid];i=int(np.argmin(abs(b['x']-x)))
        if abs(b['x'][i]-x)>1e-6:raise ModelError('A load/connection missed its beam mesh node.')
        return int(b['dofs'][i,0])
    intervals=[(q,[]) for q in model.get('loads',[]) if q['kind']=='Uniform']
    for b in model['beams']:
        nb=nodes[b['id']];W=0.;Wx=0.
        for i,(xa,xb) in enumerate(zip(nb['x'][:-1],nb['x'][1:])):
            L=xb-xa;pp=[];area_int=0.
            for t,w in zip(GROOT,GWEIGHT):
                xx=(xa+xb)/2+t*L/2
                try:s=g.props(b['id'],xx,shear=analysis['timoshenko'],coupled=coupled)
                except ModelError as exc:raise ModelError(f"{b['name']} at x={xx:.4f}: {exc}") from exc
                pp.append((w*L/2,xx-xa,s));area_int+=w*L/2*s.A
            # Also validate actual minimum sections at both ends, not only quadrature points.
            for xx in [xa+min(L*1e-6,1e-7),xb-min(L*1e-6,1e-7)]:g.props(b['id'],xx)
            wi=mat['density']*area_int;W+=wi;Wx+=wi*(xa+xb)/2
            q=-(wi/L)*factor if sw else 0.
            for load,covered in intervals:
                if load['beam']==b['id'] and load['x'] <= xa+L/2 < load['end']:
                    covered.append(L)
                    q+=load['value']/(load['end']-load['x'])*factor
            formulation=coupled_element_flexibility if coupled else element_flexibility
            ke,fe,J,H=formulation(L,E,G,pp,analysis['timoshenko'],q)
            ids=nb['dofs'][i:i+2].flatten()
            for j,a in enumerate(ids):
                f[a]+=fe[j]
                for k,bb in enumerate(ids):K[a,bb]+=ke[j,k]
            elems.append(Element(b['id'],float(xa),float(xb),ids,ke,fe,float(q),pp,coupled,element_maps(L,J,H)))
        weightitems.append({'member':b['id'],'name':b['name'],'weight':W,'x':Wx/W if W else (b['x']+b['length']/2),'included':sw})
    for load,covered in intervals:
        if not covered or not math.isclose(math.fsum(covered),load['end']-load['x'],rel_tol=1e-11,abs_tol=0):
            raise ModelError(f"Uniform load {load['id']} could not be applied over its exact length. Check the load coordinates.")
    for load in model.get('loads',[]):
        if load['kind']=='Point':
            value=load['value']*factor;f[vd(load['beam'],load['x'])]+=value
            external.append({'beam':load['beam'],'x':load['x'],'F':value,'kind':'Additional load','label':load['name']})
    share=1/model['loading']['frames'] if model['loading']['equal_frames'] else model['loading']['frame_share']
    per_frame=model['loading']['coil_weight']*share
    weightshare=sum(c.get('share',1) for c in model['coils'])
    coils=[]
    for c in model['coils']:
        W=per_frame*c.get('share',1)/weightshare if weightshare else 0.
        f[coil_dofs[c['id']]]-=W*factor
        coils.append({**c,'weight':W,'applied_weight':W*factor})
    rods=[]
    for r in model['rods']:
        ya,yn,L=rod_geometry(r,g);a=thread_area(r['diameter'],r['tpi']);rm=model['materials']['rod']
        volume=math.pi*r['diameter']**2/4*(yn-ya);W=volume*rm['density']
        rr={**r,'weld_y_value':ya,'nut_y_value':yn,'effective_length':L,'At':a,'k':rm['E']*a/L,'weight':W};rods.append(rr)
        if sw:
            f[vd(r['weld'],r['x'])]-=W*factor
            external.append({'beam':r['weld'],'x':r['x'],'F':-W*factor,'kind':'Rod self-weight','label':r['id']+' weight'})
        rod_rect=box(r['x']-r['diameter']/2,ya,r['x']+r['diameter']/2,yn)
        for c in model['coils']:
            if rod_rect.intersection(Point(c['x'],c['y']).buffer(c['r'],quad_segs=64)).area>1e-6:
                raise ModelError(r['name']+' intersects '+c['name']+'. Move the rod or coil.')
    rows=[];meta=[];ks=[];gaps=[]
    ordered_pins=sorted(model['pins'],key=lambda p:p['x'])
    reference_pins=[ordered_pins[0],ordered_pins[-1]] if model['loading']['equal_reactions'] else ordered_pins
    fixed_vertical={vd(p['beam'],p['x']) for p in reference_pins}
    ck=0. # Bearing is an exact inequality in the QP, not a penalty spring.
    def add(terms,kind,label,x,gap0,k,**kw):
        # Two prescribed zero elevations already satisfy this contact. Its
        # zero force removes a redundant constraint and fixes the otherwise
        # indeterminate sharing of coincident support reactions.
        if kind=='beam_contact' and all(dof in fixed_vertical for dof,value in terms):return
        rows.append(terms);ks.append(k);gaps.append(gap0)
        meta.append({'kind':kind,'label':label,'x':float(x),'initial_gap':float(gap0),'k':float(k),**kw})
    # Coil contacts: choose the closest actual remaining surface on each side.
    for c in coils:
        lower=[];upper=[]
        for b in model['beams']:
            if b['x']-1e-8<=c['x']<=b['x']+b['length']+1e-8:
                levels=g.levels_at(b['id'],c['x'])
                for a,z in levels:
                    if z<=c['y']-c['r']+1e-7:lower.append((z,b['id']))
                    if a>=c['y']+c['r']-1e-7:upper.append((a,b['id']))
        for side,candidates in [('lower',lower),('upper',upper)]:
            chosen=c.get(side,'Auto')
            if chosen=='None':continue
            if chosen!='Auto':candidates=[x for x in candidates if x[1]==chosen]
            if not candidates:
                if chosen not in ['Auto','None']:raise ModelError(c['name']+': selected '+side+' beam has no valid bearing face at this coil.')
                if side=='lower' and c['applied_weight']>0:raise ModelError(c['name']+': no lower bearing surface. Change its position or add a supporting beam.')
                continue
            surface,bid=(max(candidates) if side=='lower' else min(candidates))
            bc=vd(bid,c['x']);tc=coil_dofs[c['id']]
            if side=='lower':terms=[(tc,1.),(bc,-1.)];gap0=c['y']-c['r']-surface
            else:terms=[(bc,1.),(tc,-1.)];gap0=surface-c['y']-c['r']
            add(terms,'coil_'+side,c['id'],c['x'],max(0.,gap0),ck,beam=bid,coil=c['id'],surface_y=surface)
    # A rod pulls its welded beam upward and its nut-bearing beam downward.
    for r in rods:
        add([(vd(r['weld'],r['x']),1.),(vd(r['nut'],r['x']),-1.)],
            'rod',r['id'],r['x'],0.,r['k'],weld=r['weld'],nut=r['nut'])
    # Exact bearing inequalities at common mesh stations.
    # Candidate surfaces can close an initial gap; the closest intervening member
    # carries the load first, so no separate guessed beam/beam tie is introduced.
    for ia,a in enumerate(model['beams']):
        for b in model['beams'][ia+1:]:
            if any(q.get('section_type')=='Custom properties' for q in (a,b)):
                continue  # a schematic box is not a physical contact face
            common=np.intersect1d(nodes[a['id']]['x'],nodes[b['id']]['x'])
            if len(common)<2:continue
            for ix,x in enumerate(common):
                ga=g.section(a['id'],x)
                gb=g.section(b['id'],x)
                if ga.intersection(gb).area>1e-7:raise ModelError(a['name']+' overlaps '+b['name']+f' at x={x:g}. Combine welded pieces into one layer or adjust offsets.')
                for low,up,lower_shape,upper_shape in [(a['id'],b['id'],ga,gb),(b['id'],a['id'],gb,ga)]:
                    gap=vertical_bearing_gap(lower_shape,upper_shape)
                    if gap is not None:
                        add([(vd(up,x),1.),(vd(low,x),-1.)],'beam_contact',low+'/'+up,x,gap,ck,lower=low,upper=up)
    B=sparse.lil_matrix((len(rows),n))
    for i,rr in enumerate(rows):
        for j,v in rr:B[i,j]=v
    pins=sorted(model['pins'],key=lambda p:p['x']);pin_dofs=[vd(p['beam'],p['x']) for p in pins]
    # Force/moment bookkeeping is taken directly from the assembled generalized
    # loads. Nodal couples from distributed loads are included in the moment.
    xd=np.zeros(n);rot=np.zeros(n,dtype=bool);vertical=np.zeros(n,dtype=bool);vertical_rot=np.zeros(n,dtype=bool)
    for bid,b in nodes.items():
        xd[b['dofs'][:,0]]=b['x'];rot[b['dofs'][:,1::2]]=True
        vertical[b['dofs'][:,0]]=True;vertical_rot[b['dofs'][:,1]]=True
    for c in coils:xd[coil_dofs[c['id']]]=c['x'];vertical[coil_dofs[c['id']]]=True
    audit=load_audit(model,weightitems,rods,vertical,vertical_rot,xd,f,span)
    total=audit['input_load_downward'];moment=audit['input_load_moment']
    prescribed=np.zeros(n);equal_values=[]
    if model['loading']['equal_reactions']:
        eq=total/len(pins);unbalanced=eq*sum(p['x'] for p in pins)-moment
        if abs(unbalanced)>max(1e-4,abs(total)*span*1e-7):
            raise ModelError(f'Equal lifting reactions leave {unbalanced:,.3f} lbf·in unbalanced. The entered load resultant is not at the mean lifting-point position. Uncheck equal reactions or revise the balanced layout.')
        for p,d in zip(pins,pin_dofs):prescribed[d]+=eq;equal_values.append(eq)
        fixed=np.array([pin_dofs[0],pin_dofs[-1]],int)
    else:fixed=np.array(pin_dofs,int)
    lateral_fixed=[];references=[]
    if coupled:
        constraints=[] if analysis.get('free_lateral',True) else analysis.get('lateral_constraints',[])
        for bid,nb in nodes.items():
            affine_rows=[]
            for q in [q for q in constraints if q['beam']==bid]:
                i=int(np.argmin(abs(nb['x']-q['x'])))
                if abs(nb['x'][i]-q['x'])>1e-6:raise ModelError('A lateral restraint missed its mesh station.')
                axes=[2,3] if q['kind']=='Displacement and rotation' else [2] if q['kind']=='Displacement' else [3]
                for axis in axes:
                    dof=int(nb['dofs'][i,axis]);fixed=np.r_[fixed,dof]
                    affine_rows.append([1.,(q['x']-nb['x'][0])/span] if axis==2 else [0.,1.])
                    lateral_fixed.append({**q,'dof':dof,'component':'w' if axis==2 else 'psi'})
            # Complete only the two unloaded lateral rigid-body modes. These
            # reference conditions must develop zero physical force/moment.
            rank=np.linalg.matrix_rank(affine_rows) if affine_rows else 0
            for i in [0,len(nb['x'])-1]:
                row=[1.,(nb['x'][i]-nb['x'][0])/span]
                newrank=np.linalg.matrix_rank(affine_rows+[row])
                if newrank>rank:
                    dof=int(nb['dofs'][i,2]);references.append(dof);fixed=np.r_[fixed,dof]
                    affine_rows.append(row);rank=newrank
    return dict(model=model,g=g,nodes=nodes,elements=elems,K=K.tocsc(),f=f,prescribed=prescribed,load_audit=audit,
      B=B.tocsr(),k=np.array(ks),gap0=np.array(gaps),meta=meta,fixed=fixed,pins=pins,pin_dofs=pin_dofs,
      coils=coils,rods=rods,weights=weightitems,external=external,total=total,moment=moment,span=span,
      equal_values=equal_values,rotational=rot,lateral_fixed=lateral_fixed,lateral_references=references,
      vertical_fixed=np.array(pin_dofs if not equal_values else [pin_dofs[0],pin_dofs[-1]],int))


def _predict_contacts(a,eps):
    """Independent OSQP prediction if the closed-contact initial set cycles.

    A prediction is never reported. We require a verified mixed solution.
    """
    import osqp
    K0=a['K'];n=K0.shape[0];f=a['f']+a['prescribed'];B=a['B'];g0=a['gap0']
    rodrows=[i for i,q in enumerate(a['meta']) if q['kind']=='rod'];nr=len(rodrows)
    base=K0+sparse.eye(n,format='csc')*eps
    P=sparse.block_diag([base,sparse.diags([a['k'][i] for i in rodrows])],format='csc') if nr else base
    extra=sparse.lil_matrix((len(a['meta']),nr))
    for j,i in enumerate(rodrows):extra[i,j]=1.
    A1=sparse.hstack([B,extra.tocsr()],format='csc')
    supports=sparse.lil_matrix((len(a['fixed']),n+nr))
    for i,d in enumerate(a['fixed']):supports[i,d]=1.
    parts=[A1,supports.tocsc()]
    lower=[-g0,np.zeros(len(a['fixed']))];upper=[np.full(len(g0),np.inf),np.zeros(len(a['fixed']))]
    if nr:
        ext=sparse.hstack([sparse.csc_matrix((nr,n)),sparse.eye(nr)],format='csc')
        parts.append(ext);lower.append(np.zeros(nr));upper.append(np.full(nr,np.inf))
    A=sparse.vstack(parts,format='csc');lo=np.concatenate(lower);hi=np.concatenate(upper)
    scaling=np.ones(n+nr)
    for node in a['nodes'].values():scaling[node['dofs'][:,1::2]]=1/max(a['span'],1.)
    D=sparse.diags(scaling);force_scale=max(100.,abs(a['total']))
    Ps=sparse.triu(D@P@D/force_scale,format='csc');As=A@D
    qs=np.r_[-f,np.zeros(nr)]*scaling/force_scale
    solver=osqp.OSQP()
    solver.setup(P=Ps,q=qs,A=As.tocsc(),l=lo,u=hi,verbose=False,
       eps_abs=1e-6,eps_rel=1e-6,max_iter=20000,polishing=True,
       polish_refine_iter=10,adaptive_rho_interval=50,check_termination=25)
    result=solver.solve(raise_error=False)
    if result.info.status_val not in (1,2,7) or result.y is None or not np.isfinite(result.y).all():
        raise ModelError('Contact solution was not verified. Check restraints, joint positions and bearing surfaces.')
    return np.flatnonzero(result.y[:len(g0)] < -1.e-9), result.info


def solve_contact(a):
    """Compression-only contacts and tension-only rods with finite stiffness."""
    f=a['f']+a['prescribed']
    rodrows=[i for i,q in enumerate(a['meta']) if q['kind']=='rod']
    eps=float(a['model']['analysis'].get('regularization',1e-6))
    if not 0 <= eps <= 1e-6:
        raise ModelError('Numerical stabilization must be between 0 and 1e-6.')
    # Avoid a mesh-dependent spring bias whenever the physical system has
    # a unique solution. An unloaded floating part can require the reference.
    result=solve_mixed(a,f,0.)
    if result is not None:
        eps=0.
    elif eps:
        result=solve_mixed(a,f,eps)
    predictor=None
    if result is None:
        active,predictor=_predict_contacts(a,eps)
        result=solve_mixed(a,f,eps,active)
    if result is None:
        raise ModelError('No verified contact solution. Review the load path, support layout, ties and bearing geometry.')
    full,gap,lam,residual,steps,energy,compatibility=result
    if not all(np.isfinite(d).all() for d in [full,gap,lam,residual]):
        raise ModelError('Non-finite contact solution. Check units, geometry and support positions.')
    ground=eps*full
    free=np.setdiff1d(np.arange(len(full)),a['fixed']);freeerr=float(abs(residual[free]).max())
    normload=max(1.,abs(a['total']))
    if freeerr>max(.02,normload*3e-5):raise ModelError(f'Contact solution residual is {freeerr:.3g}; the current numerical solution is not accepted. Adjust mesh/geometry.')
    contactrows=[i for i in range(len(gap)) if i not in rodrows]
    if contactrows and min(gap[contactrows]) < -1e-5:raise ModelError('Contact penetration exceeds the solver tolerance; this result is not accepted.')
    if contactrows and max(abs(lam[contactrows]*gap[contactrows]))>max(.001,normload*1e-6):raise ModelError('Contact force/gap complementarity failed; this result is not accepted.')
    if rodrows and max(abs(lam[rodrows]-a['k'][rodrows]*np.maximum(-gap[rodrows],0.)))>max(.01,normload*1e-5):raise ModelError('Rod force/extension compatibility failed; this result is not accepted.')
    if max(abs(ground))>max(.001,normload*1e-6):raise ModelError('A member has an unsupported mechanism. Add its missing physical contact or connection.')
    if a['equal_values'] and max(abs(residual[a['vertical_fixed']]))>max(.005,normload*1e-5):raise ModelError('Equal reactions require an additional support force in this layout. Use calculated reactions.')
    if a['lateral_references'] and max(abs(residual[a['lateral_references']]))>max(.005,normload*1e-5):
        raise ModelError('The lateral reference conditions carry a physical reaction. Review the lateral restraints.')
    history=[{'iteration':steps,'residual':freeerr,'active':int((lam>max(1e-5,normload*1e-8)).sum()),
              'energy':energy,'status':'Verified mixed beam/contact solution',
              'compatibility_error':compatibility,'stabilization_used':eps,'OSQP_prediction_steps':int(predictor.iter) if predictor else 0}]
    return full,gap,lam,residual,history,freeerr,float(max(abs(ground)))

def recover_element(e,u,g,model,s):
    """Force-based recovery integrates curvature and shear (not cubic interpolation)."""
    if e.coupled:return recover_coupled_element(e,u,g,model,s)
    s=float(s);end=e.end_forces(u);V0,M0=end[0],end[1]
    V=V0+e.q*s;M=-M0+V0*s+e.q*s*s/2
    E=model['materials']['frame']['E'];nu=model['materials']['frame']['nu'];G=E/(2*(1+nu))
    a=0.;bb=0.;sh=0.
    if s>0:
        for t,w in zip(GROOT,GWEIGHT):
            xx=s/2*(1+t);ss=g.props(e.beam,e.x0+xx,shear=model['analysis']['timoshenko'])
            mm=-M0+V0*xx+e.q*xx*xx/2
            vv=V0+e.q*xx
            a+=s/2*w*mm/(E*ss.I);bb+=s/2*w*(s-xx)*mm/(E*ss.I)
            if model['analysis']['timoshenko']:sh+=s/2*w*vv/(G*ss.As)
    theta=u[e.dofs[1]]+a;v=u[e.dofs[0]]+u[e.dofs[1]]*s+bb-sh
    # At component-length changes use the section on this element's own side.
    px=_section_station(e,s)
    sec=g.props(e.beam,px)
    st=-M*sec.ctop/sec.I;sb=M*sec.cbottom/sec.I
    return {'x':e.x1 if s==e.L else e.x0+s,'V':float(V),'M':float(M),'v':float(v),'theta':float(theta),
       'stress_top':float(st),'stress_bottom':float(sb),'stress':float(max(abs(st),abs(sb))),
       'A':sec.A,'I':sec.I,'yc':sec.yc,'ctop':sec.ctop,'cbottom':sec.cbottom,
       'v_reference':float(u[e.dofs[0]]),'rotation_term':float(u[e.dofs[1]]*s),'bending_term':float(bb),'shear_term':float(-sh),
       'element_start':e.x0,'element_end':e.x1,'side':'right' if s==0 else 'left' if s==e.L else 'interior'}


def _section_station(e,s):
    """Keep both material limits at a step, even beside a short element."""
    inset=min(e.L/4,1e-8)
    return min(max(e.x0+s,e.x0+inset),e.x1-inset)


def _fiber_matrix(e,g,px,sec):
    """Coordinates (z, y) and coefficients mapping the two moments to stress."""
    if g.beams[e.beam].get('section_type')=='Custom properties':
        vertices=[(z,y) for z in [sec.zmin,sec.zmax] for y in [sec.ymin,sec.ymax]]
    else:
        vertices=[(z,y) for p in polygons(g.section(e.beam,px))
                  for ring in [p.exterior,*p.interiors] for z,y in ring.coords]
    vertices=np.asarray(vertices)
    offsets=vertices[:,::-1]-[sec.yc,sec.zc]
    return vertices,-offsets@bending_compliance(sec,1.)


def recover_coupled_element(e,u,g,model,s):
    s=float(s);end=e.end_forces(u)
    V=np.array([end[0]+e.q*s,end[2]])
    M=np.array([-end[1]+end[0]*s+e.q*s*s/2,-end[3]+end[2]*s])
    mat=model['materials']['frame'];E=mat['E'];G=E/(2*(1+mat['nu']))
    shear=model['analysis']['timoshenko'];turn=np.zeros(2);bend=np.zeros(2);sh=np.zeros(2)
    if s>0:
        for root,weight in zip(GROOT,GWEIGHT):
            x=s/2*(1+root);sec=g.props(e.beam,e.x0+x,shear=shear,coupled=True)
            mm=np.array([-end[1]+end[0]*x+e.q*x*x/2,-end[3]+end[2]*x])
            curvature=bending_compliance(sec,E)@mm
            turn+=s/2*weight*curvature;bend+=s/2*weight*(s-x)*curvature
            if shear:sh+=s/2*weight*np.array([(end[0]+e.q*x)/(G*sec.As),end[2]/(G*sec.Asz)])
    origin=u[e.dofs[[0,2]]];rotation=u[e.dofs[[1,3]]]
    displacement=origin+rotation*s+bend-sh;angle=rotation+turn
    px=_section_station(e,s)
    sec=g.props(e.beam,px,coupled=True)
    vertices,fibers=_fiber_matrix(e,g,px,sec)
    stresses=fibers@M
    critical=int(np.argmax(np.abs(stresses)))
    top=stresses[abs(vertices[:,1]-sec.ymax)<1e-7]
    bottom=stresses[abs(vertices[:,1]-sec.ymin)<1e-7]
    return {'x':e.x1 if s==e.L else e.x0+s,'V':float(V[0]),'M':float(M[0]),'v':float(displacement[0]),'theta':float(angle[0]),
       'lateral_V':float(V[1]),'lateral_M':float(M[1]),'w':float(displacement[1]),'psi':float(angle[1]),
       'stress_top':float(max(top,key=abs)),'stress_bottom':float(max(bottom,key=abs)),
       'stress':float(abs(stresses[critical])),'stress_signed':float(stresses[critical]),
       'stress_min':float(min(stresses)),'stress_max':float(max(stresses)),
       'critical_z':vertices[critical][0]-sec.zc,'critical_y':vertices[critical][1]-sec.yc,
       'A':sec.A,'I':sec.I,'Iyy':sec.Iyy,'Izy':sec.Izy,'yc':sec.yc,'ctop':sec.ctop,'cbottom':sec.cbottom,
       'v_reference':float(origin[0]),'rotation_term':float(rotation[0]*s),'bending_term':float(bend[0]),'shear_term':float(-sh[0]),
       'w_reference':float(origin[1]),'lateral_rotation_term':float(rotation[1]*s),'lateral_bending_term':float(bend[1]),'lateral_shear_term':float(-sh[1]),
       'element_start':e.x0,'element_end':e.x1,'side':'right' if s==0 else 'left' if s==e.L else 'interior'}


def _prismatic_extrema(e,u,g,mat,shear,sec,end):
    """Stationary points of exact displacement and fiber stress polynomials."""
    E=mat['E']; G=E/(2*(1+mat['nu']))
    compliance=bending_compliance(sec,E) if e.coupled else np.array([[1/(E*sec.I)]])
    n=len(compliance)
    force=end[:2*n:2]
    moment=-end[1:2*n:2]
    q=np.zeros(n); q[0]=e.q
    inv_ga=np.zeros(n)
    if shear:
        inv_ga[0]=1/(G*sec.As)
        if e.coupled:inv_ga[1]=1/(G*sec.Asz)
    # v' = theta - V/GA. Solve in s/L to avoid ill-scaled powers of length.
    slopes=np.column_stack((u[e.dofs[1:2*n:2]]-force*inv_ga,
                            (compliance@moment-q*inv_ga)*e.L,
                            compliance@force*(e.L**2/2),
                            compliance@q*(e.L**3/6)))
    for poly in slopes:
        for root in np.roots(poly[::-1]):
            if abs(root.imag)<1e-10 and 0<root.real<1:
                yield float(root.real*e.L)

    # Planar stress is proportional to M. In two planes each material
    # vertex has its own quadratic stress, potentially peaking away from V=0.
    if e.coupled and e.q:
        _,fibers=_fiber_matrix(e,g,e.x0+e.L/2,sec)
        linear=fibers@force
        second=fibers@q
        roots=np.divide(-linear,second,out=np.zeros_like(linear),where=second!=0)
        inside=(roots>0)&(roots<e.L)
        if np.any(inside):
            # Only the largest absolute interior vertex value can govern.
            extrema=fibers[inside]@moment+0.5*linear[inside]*roots[inside]
            yield float(roots[inside][np.argmax(abs(extrema))])


def _cut_stress_extrema(e,g,end,rows):
    """Bracket stress peaks on a changing section independently of deflection.

    Probe in both end quarters even if the node beats the first plot sample.
    A coil can leave a narrow flange with its maximum just inside that node.
    Search uses section geometry only, without repeating shear integration.
    """
    def stress(s):
        px=_section_station(e,s)
        sec=g.props(e.beam,px,coupled=e.coupled)
        mv=-end[1]+s*(end[0]+e.q*s/2)
        if not e.coupled:
            return abs(mv)*max(sec.ctop,sec.cbottom)/sec.I
        _,fibers=_fiber_matrix(e,g,px,sec)
        return float(np.max(abs(fibers@[mv,-end[3]+end[2]*s])))

    values={s:r['stress'] for s,r in rows.items()}
    for fraction in (3/8,1/8,1/32,1/128,1/512,1/2048,1/8192,1/32768):
        for s in (fraction*e.L,(1-fraction)*e.L):
            values[s]=stress(s)
    stations=sorted(values)
    for left,mid,right in zip(stations,stations[1:],stations[2:]):
        if values[mid]<max(values[left],values[right]):continue
        if values[mid]==values[left]==values[right]:continue
        opt=minimize_scalar(lambda s:-stress(s),bounds=(left,right),method='bounded',
                            options={'xatol':max(1e-10,e.L*1e-9)})
        # A cusp or change of governing vertex need not be unimodal.
        yield float(opt.x) if opt.success and -opt.fun>=values[mid] else mid


def _cut_movement_extrema(e,u,g,model,rows):
    """Bracket turning points, including those between a node and its first sample."""
    shear=model['analysis']['timoshenko']
    mat=model['materials']['frame'];G=mat['E']/(2*(1+mat['nu']))
    def slope(s,i):
        r=rows.get(s)
        if r is None:r=recover_element(e,u,g,model,s)
        value=r['psi' if i else 'theta']
        if shear:
            sec=g.props(e.beam,_section_station(e,s),shear=True,coupled=e.coupled)
            value-=r['lateral_V' if i else 'V']/(G*(sec.Asz if i else sec.As))
        return value
    stations=sorted(rows)
    for i in range(2 if e.coupled else 1):
        slopes=[slope(s,i) for s in stations]
        for l,r,dl,dr in zip(stations,stations[1:],slopes,slopes[1:]):
            if dl*dr<0:
                yield brentq(slope,l,r,args=(i,),xtol=max(1e-10,e.L*1e-9))


def _element_samples(e,u,g,model,refine):
    rows={s:recover_element(e,u,g,model,s) for s in (0.,e.L/4,e.L/2,3*e.L/4,e.L)}
    tol=4*max(math.ulp(e.x0),math.ulp(e.x1),math.ulp(e.L))
    end=e.end_forces(u)
    if e.q:
        s0=float(-end[0]/e.q)
        if tol<s0<e.L-tol:rows[s0]=recover_element(e,u,g,model,s0)
    if refine:
        sec=e.points[0][2]
        uniform=(all(point[2]==sec for point in e.points)
                 and all(r['A']==sec.A and r['I']==sec.I for r in rows.values()))
        if uniform:
            extra=set(_prismatic_extrema(e,u,g,model['materials']['frame'],
                                         model['analysis']['timoshenko'],sec,end))
        else:
            extra=set(_cut_stress_extrema(e,g,end,rows))
            extra.update(_cut_movement_extrema(e,u,g,model,rows))
        for s in sorted(extra):
            if all(abs(s-x)>tol for x in rows):rows[s]=recover_element(e,u,g,model,s)
    return [rows[s] for s in sorted(rows)]


def solve_frame(model,elements_per_span=None,refine_peaks=True):
    model=copy.deepcopy(model);a=assemble(model,elements_per_span)
    u,gap,lam,res,history,err,ground=solve_contact(a)
    validate_contact_solution(a,u,gap,lam)
    g=a['g'];forces=[];pointloads=list(a['external'])
    for meta,ff,gg in zip(a['meta'],lam,gap):
        q={**meta,'force':float(ff),'gap':float(gg),'active':bool(ff>max(1e-5,abs(a['total'])*1e-8))};forces.append(q)
        if q['kind']=='coil_lower':pointloads.append({'beam':q['beam'],'x':q['x'],'F':-ff,'kind':'Coil contact','label':q['label']+' lower'})
        elif q['kind']=='coil_upper':pointloads.append({'beam':q['beam'],'x':q['x'],'F':ff,'kind':'Coil contact','label':q['label']+' upper'})
        elif q['kind']=='rod':
            pointloads.extend([{'beam':q['weld'],'x':q['x'],'F':ff,'kind':'Rod tension','label':q['label']},
                              {'beam':q['nut'],'x':q['x'],'F':-ff,'kind':'Rod tension','label':q['label']}])
        else:
            pointloads.extend([{'beam':q['lower'],'x':q['x'],'F':-ff,'kind':'Beam bearing','label':'Bearing'},
                              {'beam':q['upper'],'x':q['x'],'F':ff,'kind':'Beam bearing','label':'Bearing'}])
    reactions=[]
    for i,(p,d) in enumerate(zip(a['pins'],a['pin_dofs'])):
        rr=a['equal_values'][i] if a['equal_values'] else res[d]
        if rr < -max(.005,abs(a['total'])*1e-6):
            raise ModelError(f'Lifting hole {p["id"]} requires a downward reaction of {abs(rr):,.3f} lbf. A chain cannot provide that force in this level vertical-force model. Review lifting positions/loading or analyze the actual rigging.')
        pp={**p,'force':float(rr),'v':float(u[d])};reactions.append(pp)
        pointloads.append({'beam':p['beam'],'x':p['x'],'F':rr,'kind':'Lifting reaction','label':p['id']})
    for rr in a['rods']:
        link=next(q for q in forces if q['kind']=='rod' and q['label']==rr['id'])
        rr.update(tension=link['force'],extension=link['force']/rr['k'],stress=link['force']/rr['At'])
    results={};balance=[];maxrecovery=0.
    for b in model['beams']:
        ee=[e for e in a['elements'] if e.beam==b['id']];samples=[]
        for e in ee:
            ss=_element_samples(e,u,g,model,refine_peaks)
            maxrecovery=max(maxrecovery,abs(ss[-1]['v']-u[e.dofs[len(e.dofs)//2]]))
            if e.coupled:maxrecovery=max(maxrecovery,abs(ss[-1]['w']-u[e.dofs[6]]))
            samples.extend(ss)
        peakstress=max(samples,key=lambda x:x['stress']);peakM=max(samples,key=lambda x:abs(x['M']));peakv=max(samples,key=lambda x:abs(x['v']))
        ll=[q for q in pointloads if q['beam']==b['id']]
        fy=sum(q['F'] for q in ll)+sum(e.q*e.L for e in ee)
        mz=sum(q['F']*q['x'] for q in ll)+sum(e.q*e.L*(e.x0+e.x1)/2 for e in ee)
        balance.append({'beam':b['id'],'force_residual':float(fy),'moment_residual':float(mz)})
        # Contributions to the cut's bending moment use actual solved point forces.
        x=peakstress['x'];terms=[]
        for kind in sorted({q['kind'] for q in ll}):
            terms.append({'name':kind,'value':sum(q['F']*(x-q['x']) for q in ll if q['kind']==kind and q['x']<=x+1e-8)})
        distributed=0.
        for e in ee:
            h=max(0,min(x,e.x1)-e.x0)
            distributed+=e.q*(h*(x-e.x0)-h*h/2)
        terms.append({'name':'Distributed gravity / loads','value':distributed})
        results[b['id']]={'beam':b,'samples':samples,'peak_stress':peakstress,'peak_moment':peakM,'peak_deflection':peakv,
                         'point_loads':ll,'moment_terms':terms}
        if model['analysis'].get('coupled_bending'):
            results[b['id']].update(peak_lateral_deflection=max(samples,key=lambda x:abs(x['w'])),
                                   peak_lateral_moment=max(samples,key=lambda x:abs(x['lateral_M'])))
    total=a['total'];rrsum=sum(p['force'] for p in reactions)
    checks={**a['load_audit'],'total_downward':total,'coil_load_per_frame':sum(c['weight'] for c in a['coils']),
      'reaction_sum':rrsum,'vertical_residual':rrsum-total,
      'moment_residual':sum(p['force']*p['x'] for p in reactions)-a['moment'],
      'free_residual':err,'stabilizer_max_force':ground,'max_contact_penetration':max([max(0,-q['gap']) for q in forces if q['kind']!='rod'] or [0]),
      'max_recovery_mismatch':maxrecovery,'beam_equilibrium':balance,'dofs':len(u),'elements':len(a['elements']),
      'iterations':history[-1]['iteration'],'mesh_divisions':int(elements_per_span or model['analysis']['elements'])}
    free_mask=np.ones(len(u),dtype=bool);free_mask[a['fixed']]=False
    checks['free_force_residual']=float(max(abs(res[free_mask&~a['rotational']]),default=0.))
    checks['free_moment_residual']=float(max(abs(res[free_mask&a['rotational']]),default=0.))
    tol=max(.02,abs(total)*3e-5)
    if not math.isfinite(maxrecovery) or maxrecovery>max(1e-8,a['span']*1e-10):
        raise ModelError('Recovered beam movement is inconsistent with nodal movement. Results withheld.')
    if any(abs(row['force_residual'])>tol or abs(row['moment_residual'])>tol*a['span'] for row in balance):
        raise ModelError('Individual beam equilibrium failed. Review connections and loading.')
    if abs(checks['vertical_residual'])>tol or abs(checks['moment_residual'])>tol*a['span']:raise ModelError('Global force/moment balance failed. Inspect supports and contact connections.')
    coupled=model['analysis'].get('coupled_bending',False)
    mode='Coupled vertical and lateral bending' if coupled else 'Simplified planar bending'
    notes=[mode+'. Local notch, weld, lug, block and tube-wall strength require separate assessment.',
       'Coil cutouts modify the section and stiffness; circular geometry is polygonized for custom curved outlines.',
       'Coils are rigid vertical spacers; bearing is frictionless and represented by vertical resultants.',
       'Rod free-length auto values are geometric estimates. Override them to match the actual welded attachment and nut seat.']
    if model['materials']['rod']['name']=='ASTM A193 B7' and model['rods']:
        notes.append('B7 strengths describe supplied heat-treated rod. They do not establish the strength of its welded attachment/heat-affected region.')
    lateral_reactions=[{k:v for k,v in q.items() if k!='dof'}|{'reaction':float(res[q['dof']])} for q in a['lateral_fixed']]
    checks['bending_mode']=mode
    if coupled:
        notes.append('Lateral contacts and tie rods retain the vertical-only load path. Lateral bending uses centroidal force resultants and excludes eccentric-load torsion.')
        notes.append('Free lateral movement is reported relative to each member end-to-end reference chord.' if model['analysis'].get('free_lateral',True) else 'User-entered lateral restraints hold the selected lateral displacement or bending rotation at zero. Remaining unloaded rigid-body modes use zero-reaction reference conditions.')
        if any(b.get('section_type')=='Custom properties' for b in model['beams']):
            notes.append('Manual section stresses use the bounding rectangle defined by the entered centroid-to-edge distances. Draw the actual section to locate exact material-fiber peaks.')
    return Solution(model,g,a['nodes'],a['elements'],u,forces,reactions,results,a['weights'],pointloads,a['coils'],a['rods'],checks,history,a['K'],a['B'],a['f'],notes,lateral_reactions)


def critical_samples(result,quantity):
    pp=result['samples'];vals=[float(x[quantity]) for x in pp];idx={0,len(pp)-1,int(np.argmax(vals)),int(np.argmin(vals))}
    for i in range(1,len(pp)-1):
        if pp[i-1]['x']==pp[i]['x'] or pp[i+1]['x']==pp[i]['x']:continue
        if (vals[i]>vals[i-1] and vals[i]>vals[i+1]) or (vals[i]<vals[i-1] and vals[i]<vals[i+1]):idx.add(i)
    return [pp[i] for i in sorted(idx)]


def _mesh_quantities(solution):
    """Use physical IDs. Bearing nodes change with mesh density."""
    values = {}
    for bid, r in solution.beam_results.items():
        values[bid, 'Peak stress', 'psi'] = r['peak_stress']['stress']
        values[bid, 'Peak stress position x', 'in'] = r['peak_stress']['x']
        values[bid, 'Peak movement', 'in'] = abs(r['peak_deflection']['v'])
        if 'peak_lateral_deflection' in r:
            values[bid, 'Peak lateral movement', 'in'] = abs(r['peak_lateral_deflection']['w'])
    for r in solution.rods:
        values[r['id'], 'Rod tension', 'lbf'] = r['tension']
    for r in solution.reactions:
        values[r['id'], 'Lifting reaction', 'lbf'] = r['force']
    for r in solution.lateral_reactions:
        is_force = r['component']=='w'
        identifier = r.get('id') or f"{r['beam']} @ {r['x']:g}"
        values[identifier, 'Lateral reaction' if is_force else 'Lateral couple',
               'lbf' if is_force else 'lbf·in'] = r['reaction']
    pairs = {}
    for q in solution.forces:
        if q['kind'] in ('coil_lower','coil_upper'):
            name = 'Lower bearing' if q['kind']=='coil_lower' else 'Upper bearing'
            values[q['beam'], f"{name} / {q['coil']}", 'lbf'] = q['force']
        elif q['kind']=='beam_contact':
            pairs.setdefault((q['lower'], q['upper']), []).append(q)
    for (lower, upper), group in pairs.items():
        bid = f'{lower} / {upper}'
        values[bid, 'Beam bearing resultant', 'lbf'] = math.fsum(q['force'] for q in group)
        values[bid, 'Bearing moment about x = 0', 'lbf·in'] = math.fsum(q['force']*q['x'] for q in group)
    return values


def mesh_check(solution):
    n=solution.checks['mesh_divisions']
    if n>=400:raise ModelError('This design already uses the maximum 400 mesh divisions. A finer comparison is not available in this app.')
    other=solve_frame(solution.model,min(n*2,400),refine_peaks=True)
    current, refined = _mesh_quantities(solution), _mesh_quantities(other)
    rows=[]
    for key in dict.fromkeys([*current, *refined]):
        bid, name, units = key
        a, b = float(current.get(key,0.)), float(refined.get(key,0.))
        # A percentage has no meaning for the choice of coordinate origin
        # or a vanishing denominator. Always show the dimensional change.
        pct = None if abs(b)<1e-8 or name=='Peak stress position x' else 100*(b-a)/abs(b)
        rows.append(dict(beam=bid,quantity=name,units=units,current=a,refined=b,
                         absolute_change=abs(b-a),change_percent=pct))
    return rows
