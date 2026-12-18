"""Portable, versioned input dictionaries and editable reference layouts."""
from __future__ import annotations
import copy,json,math

SCHEMA='frame-load-analyzer/1'
PRESETS={
 'CSA G40.21 44W':{'name':'CSA G40.21 44W','E':29_000_000.,'nu':.30,'density':.2836,'Fy':44_000.,'Fu':64_000.},
 'ASTM A193 B7':{'name':'ASTM A193 B7','E':29_000_000.,'nu':.30,'density':.2836,'Fy':105_000.,'Fu':125_000.},
 'Custom steel':{'name':'Custom steel','E':29_000_000.,'nu':.30,'density':.2836,'Fy':36_000.,'Fu':58_000.},
}
SECTION_TYPES=['Angle','C-channel','HSS','Angle + angle','Angle + C-channel','Angle + HSS','Section + flat bar','Custom draw','Custom properties']

def component(shape='Angle',h=3.,w=3.,t=.375,**kw):
 return dict(shape=shape,h=h,w=w,t=t,dy=0.,dz=0.,start=0.,**kw)

def new_beam(index=1,blank=False):
 b={'id':f'B{index}','name':f'Beam {index}','x':0.,'y':(index-1)*5.,'length':48.,
  'section_type':'Angle','auto_cut':True,'components':[component()],
  'manual':{'A':2.,'I':1.5,'ctop':2.,'cbottom':1.,'width':3.,'As':1.}}
 if blank:
  b.update(x=None,y=None,length=None,section_type=None,components=[])
  b['manual']={key:None for key in ['A','I','ctop','cbottom','width','As','Iyy','Izy','cleft','cright','Asz']}
 return b

def set_section_type(b,typ,blank=False):
 """Initialize a new section choice. Existing choices are retained by UI archives."""
 b['section_type']=typ
 base=component(typ) if typ in ['Angle','C-channel','HSS'] else component()
 if typ=='HSS':base.update(h=4.,w=4.,t=.25)
 if typ.startswith('Angle +'):
  other={'Angle + angle':'Angle','Angle + C-channel':'C-channel','Angle + HSS':'HSS'}[typ]
  lower=component(other,h=4. if other=='HSS' else 3.,w=4. if other=='HSS' else 3.,t=.25 if other=='HSS' else .375)
  upper=component('Angle');upper['dy']=lower['h']
  b['components']=[lower,upper]
 elif typ=='Section + flat bar':
  b['components']=[base,component('Flat bar',h=.375,w=3.,t=.375)];b['components'][1]['dy']=3.
 elif typ=='Custom draw':
  b['components']=[component('Custom draw',drawing=[])]
 elif typ=='Custom properties':
  b['auto_cut']=False
  b['components']=[]
 else:b['components']=[base]
 if blank:
  for i,c in enumerate(b['components']):
   for key in ['h','w','t']:c[key]=None
   if c['shape']!='Custom draw':c['rotation']=0
   if i:c.update(dy=None,dz=None)
  if typ=='Section + flat bar':
   b['components'][0]['shape']=None
   b['bar_placement']=None
 return b

def new_coil(index=1,blank=False):
 return {'id':f'C{index}','name':f'Coil {index}',
         'x':None if blank else 8.,'y':None if blank else 3.,'r':None if blank else 1.75,
         'share':1.,'lower':'Auto','upper':'Auto'}

def new_rod(index=1,blank=False):
 return {'id':f'T{index}','name':f'Rod {index}',
         'x':None if blank else 2.5,'diameter':None if blank else .75,'tpi':None if blank else 10.,
         'weld':None if blank else 'B1','nut':None if blank else 'B2',
         'free_length':None if blank else 5.,'auto_length':True,'weld_y':None,'nut_y':None}
def new_pin(index=1):return {'id':f'R{index}','name':f'Lift {index}','beam':'B1','x':1.5,'diameter':.75,'y':None}
def new_block(index=1):return {'id':f'P{index}','name':f'Block {index}','beam':'B2','x':16.,'y':3.,'length':2.,'height':1.,'depth':2.,'z':1.}
def next_id(items,prefix):
 existing={q['id'] for q in items};i=1
 while f'{prefix}{i}' in existing:i+=1
 return i

def duplicate_part(model,kind,ident):
 """Copy a coil or rod adjacent to its source. Assign independent identity."""
 prefix,label={'coils':('C','Coil'),'rods':('T','Rod')}[kind]
 items=model[kind]
 index=next(i for i,part in enumerate(items) if part['id']==ident)
 part=copy.deepcopy(items[index])
 number=next_id(items,prefix)
 part['id']=f'{prefix}{number}'
 names={q['name'].strip().casefold() for q in items}
 source=part['name'].strip()
 automatic=not source or source==f'{label} {ident[1:]}'
 name=f'{label} {number}' if automatic else f'{source} (copy)'
 ordinal=2
 while name.casefold() in names:
  name=f'{source or label} (copy {ordinal})'
  ordinal+=1
 part['name']=name
 items.insert(index+1,part)
 return part

def base_model():
 return {'schema':SCHEMA,'title':'Shipping frame','units':'in-lbf-psi','beams':[], 'coils':[],'rods':[],'pins':[],'blocks':[],'loads':[],
  'materials':{'frame':copy.deepcopy(PRESETS['CSA G40.21 44W']),'rod':copy.deepcopy(PRESETS['ASTM A193 B7'])},
  'loading':{'coil_weight':0.,'frames':2,'equal_frames':True,'frame_share':.5,'self_weight':False,'factor':1.,'equal_reactions':False,
             'allowable_beam':0.,'allowable_rod':0.},
  'analysis':{'elements':72,'timoshenko':True,'curve_resolution':128,'regularization':1e-6,
              'coupled_bending':False,'free_lateral':True,'lateral_constraints':[]}}

def default_model():
 """A new design starts empty; UI constructors provide explicit blank inputs."""
 return base_model()

def reset_tab(model,tab):
 """Reset the inputs owned by one tab; retain the other tabs' inputs."""
 defaults=default_model()
 if tab=='Design':
  for key in ['beams','coils','rods','pins','blocks']:model[key]=defaults[key]
  # Keep the inputs belonging to Loading and Analysis, but a replacement
  # member with the same ID must never inherit an old load or restraint.
  for item in [*model['loads'],*model['analysis'].get('lateral_constraints',[])]:
   item['beam']=None
 elif tab=='Loading':
  allowables={key:model['loading'].get(key,0.) for key in ['allowable_beam','allowable_rod']}
  for key in ['loading','loads']:model[key]=defaults[key]
  model['loading'].update(allowables)
  for coil in model['coils']:coil['share']=1.
 elif tab=='Material':
  model['materials']=defaults['materials']
  for key in ['allowable_beam','allowable_rod']:model['loading'][key]=defaults['loading'][key]
 elif tab=='Analysis':model['analysis']=defaults['analysis']
 else:raise ValueError('Unknown input tab: '+str(tab))
 if 'simple' in model['analysis']:
  from simple_config import sync
  sync(model,model['analysis']['simple'])
 return model

def two_layer_example(loaded=True):
 m=base_model();m['title']='Two-layer cut-seat frame'
 b=new_beam(1);t=new_beam(2);t.update(x=2.,y=4.,length=44.);t['components'][0].update(h=2.,flip_y=True)
 m['beams']=[b,t]
 for i,x in enumerate([8.,18.,30.,40.],1):
  c=new_coil(i);c.update(x=x);m['coils'].append(c)
 for i,x in enumerate([2.5,13.,24.,35.,45.5],1):
  r=new_rod(i);r['x']=x;m['rods'].append(r)
 for i,x in enumerate([1.5,46.5],1):
  p=new_pin(i);p['x']=x;m['pins'].append(p)
 m['loading'].update(coil_weight=2000. if loaded else 0.,self_weight=loaded)
 return m

def four_layer_example():
 m=base_model();m['title']='Four-layer cut-seat example (illustrative dimensions)'
 bottom=new_beam(1);bottom['length']=52.34375
 hss=new_beam(2);hss.update(x=3.,length=46.34375,y=5.);set_section_type(hss,'HSS')
 mid=new_beam(3);mid.update(x=3.,length=46.34375,y=9.);mid['components'][0]['h']=3.5625
 top=new_beam(4);top.update(x=3.,length=41.,y=14.);top['components'][0].update(h=2.,flip_y=True)
 m['beams']=[bottom,hss,mid,top]
 for x in [12.71875,23.46875,34.21875,44.96875]:
  c=new_coil(len(m['coils'])+1);c.update(x=x,y=3.,r=2.);m['coils'].append(c)
 for x in [7.375,18.125,28.875,39.625]:
  c=new_coil(len(m['coils'])+1);c.update(x=x,y=12.5625,r=2.);m['coils'].append(c)
 for x in [9.515625,28.84375,48.1875]:
  r=new_rod(len(m['rods'])+1);r.update(x=x,weld='B1',nut='B3');m['rods'].append(r)
 for x in [4.140625,23.46875,42.828125]:
  r=new_rod(len(m['rods'])+1);r.update(x=x,weld='B3',nut='B4');m['rods'].append(r)
 for i,x in enumerate([1.75,50.59375],1):
  p=new_pin(i);p['x']=x;m['pins'].append(p)
 m['loading'].update(coil_weight=3964.8,self_weight=True)
 return m

def block_example():
 m=base_model();m['title']='Two-layer frame with rectangular blocks'
 b=new_beam(1);t=new_beam(2);t.update(x=2.,length=44.,y=5.);set_section_type(t,'HSS');t['components'][0].update(h=2.,w=2.,t=.25)
 b['components'][0]['h']=2.
 m['beams']=[b,t]
 for x,r,y in [(8.,2.,3.),(16.,1.,2.),(22.,2.,3.),(32.,1.,2.),(40.,2.,3.)]:
  c=new_coil(len(m['coils'])+1);c.update(x=x,r=r,y=y);m['coils'].append(c)
 for i,x in enumerate([16.,32.],1):
  q=new_block(i);q.update(x=x,y=3.,height=2.);m['blocks'].append(q)
 for i,x in enumerate([3.,12.,27.,36.,45.],1):
  r=new_rod(i);r['x']=x;m['rods'].append(r)
 for i,x in enumerate([1.5,46.5],1):
  p=new_pin(i);p['x']=x;m['pins'].append(p)
 m['loading'].update(coil_weight=2000.,self_weight=True)
 return m

def welded_example():
 m=two_layer_example();m['title']='Partial-length angle welded to HSS'
 b=m['beams'][0];b.update(length=54.,x=0.,y=0.);set_section_type(b,'Angle + HSS')
 b['components'][0].update(length=54.,h=3.,w=3.,t=.25)
 b['components'][1].update(start=5.,length=44.,dy=3.,h=3.)
 m['beams'][1].update(x=5.,y=7.,length=44.)
 for c in m['coils']:c['x']+=3.;c['y']+=3.
 for r in m['rods']:r['x']+=3.
 m['pins'][1]['x']=52.5
 return m

def automatic_bar_offset(main,bar,placement):
 """Vertical offset of an automatically placed bar in its rotated orientation."""
 from frame_geometry import component_profile
 if placement not in ('Above main shape','Below main shape'):
  raise ValueError('An automatic above/below placement is required.')
 parent=component_profile(main)
 # The section builder normalizes each transformed component to its own
 # lower-left corner, then applies dy and dz. Exclude any old placement here.
 outline=component_profile({**bar,'dy':0.,'dz':0.})
 return parent.bounds[3]-outline.bounds[1] if placement=='Above main shape' else parent.bounds[1]-outline.bounds[3]


def model_json(model):return json.dumps(model,indent=2,allow_nan=False)


def _validate_saved_controls(m):
 """Reject invalid saved widget values before installing a new session model.

 Null is an editable draft value for blank inputs. Counts and checkboxes
 always have a value. Physical compatibility is checked separately at solve.
 """
 from frame_geometry import ModelError
 def fields(obj,path,required):
  if not isinstance(obj,dict):raise ModelError(f'{path} must be an object.')
  for key in required.split():
   if key not in obj:raise ModelError(f'Missing {path}.{key}.')
 def numbers(obj,path,keys,lo=None,hi=None,integer=False):
  for key in keys.split():
   if key not in obj:continue
   value=obj[key]
   if value is None and not integer:continue
   if type(value) not in (int,float) or (integer and int(value)!=value):
    raise ModelError(f'{path}.{key} must be '+('an integer.' if integer else 'a number.'))
   if lo is not None and value<lo:raise ModelError(f'{path}.{key} must be at least {lo}.')
   if hi is not None and value>hi:raise ModelError(f'{path}.{key} must be at most {hi}.')
 def flags(obj,path,keys):
  for key in keys.split():
   if key in obj and type(obj[key]) is not bool:raise ModelError(f'{path}.{key} must be true or false.')
 def choice(obj,path,key,options):
  if key in obj and obj[key] is not None and obj[key] not in options:
   raise ModelError(f'Invalid selection for {path}.{key}.')
 fields(m,'design','loading analysis materials')
 lo=m['loading'];a=m['analysis']
 fields(lo,'loading','coil_weight frames equal_frames frame_share self_weight factor equal_reactions')
 numbers(lo,'loading','frames',1,100,True)
 numbers(lo,'loading','factor',.001)
 numbers(lo,'loading','coil_weight allowable_beam allowable_rod',0)
 numbers(lo,'loading','frame_share',0,1)
 flags(lo,'loading','equal_frames self_weight equal_reactions')
 fields(a,'analysis','elements timoshenko')
 flags(a,'analysis','timoshenko coupled_bending free_lateral')
 numbers(a,'analysis','elements',8,400,True)
 numbers(a,'analysis','curve_resolution',integer=True)
 choice(a,'analysis','curve_resolution',[64,128,256,512])
 numbers(a,'analysis','regularization',0)
 if a.get('regularization',0) is None:raise ModelError('analysis.regularization must be a number.')
 fields(m['materials'],'materials','frame rod')
 for name,mat in m['materials'].items():
  path='materials.'+name
  fields(mat,path,'name E nu density Fy Fu')
  if not isinstance(mat['name'],str):raise ModelError(f'{path}.name must be text.')
  numbers(mat,path,'E density Fy Fu',.000001)
  numbers(mat,path,'nu',-.9,.489)
 constraints=a.get('lateral_constraints',[])
 if not isinstance(constraints,list):raise ModelError('Invalid lateral constraints list.')
 if any(not isinstance(q,dict) or not isinstance(q.get('id'),str) for q in constraints):
  raise ModelError('Each lateral constraint needs a text ID.')
 if len({q['id'] for q in constraints})!=len(constraints):raise ModelError('Lateral constraint IDs must be unique.')
 groups=[('beams','name x y length section_type components manual'),('coils','name x y r'),
         ('rods','name x diameter tpi weld nut'),('pins','name x beam'),
         ('blocks','name beam x y height depth length'),('loads','name beam x kind value'),
         ('lateral_constraints','beam x kind')]
 for group,required in groups:
  for q in constraints if group=='lateral_constraints' else m[group]:
   path=group+'.'+q['id']
   fields(q,path,required)
   if 'name' in q and not isinstance(q['name'],str):raise ModelError(f'{path}.name must be text.')
   for key in ['beam','lower','upper','weld','nut']:
    if q.get(key) is not None and not isinstance(q[key],str):raise ModelError(f'{path}.{key} must be a beam ID.')
   numbers(q,path,'x y z end value weld_y nut_y')
   numbers(q,path,'diameter r depth height free_length',.001)
   numbers(q,path,'length',.01 if group=='beams' else .001)
   numbers(q,path,'share',0)
   numbers(q,path,'tpi',.1)
   flags(q,path,'manual_seats auto_length auto_cut radius_mode')
   if group=='loads':choice(q,path,'kind',['Point','Uniform'])
   if group=='lateral_constraints':choice(q,path,'kind',['Displacement','Rotation','Displacement and rotation'])
   if group!='beams':continue
   choice(q,path,'section_type',SECTION_TYPES)
   choice(q,path,'bar_placement',['Above main shape','Below main shape','Custom offset'])
   fields(q['manual'],path+'.manual','')
   numbers(q['manual'],path+'.manual','A I ctop cbottom As width Iyy cleft cright Asz',.000001)
   numbers(q['manual'],path+'.manual','Izy')
   archive=q.get('_section_archive',{})
   fields(archive,path+'._section_archive','')
   for typ,components in [(q['section_type'],q['components']),*archive.items()]:
    if not isinstance(components,list):raise ModelError(f'{path}.components must be a list.')
    if typ in ('Custom properties',None):continue
    if not components:raise ModelError(f'{path} is missing section components.')
    for i,c in enumerate(components):
     cp=f'{path}.{typ}[{i}]'
     fields(c,cp,'shape')
     choice(c,cp,'shape',['Angle','HSS','C-channel','Flat bar','Custom draw'])
     if c['shape']!='Custom draw':fields(c,cp,'h w' if c['shape']=='Flat bar' else 'h w t')
     numbers(c,cp,'h w t length',.001)
     numbers(c,cp,'dy dz rotation')
     numbers(c,cp,'start',0)
     choice(c,cp,'rotation',[0,90,180,270])
     flags(c,cp,'flip_y flip_z')
     drawing=c.get('drawing',[])
     if not isinstance(drawing,list) or any(not isinstance(shape,dict) for shape in drawing):
      raise ModelError(f'{cp}.drawing must contain shape objects.')
     if len(drawing)>300:raise ModelError('A custom section is limited to 300 shapes.')
     draft=c.get('draft',[])
     if not isinstance(draft,list) or any(not isinstance(point,list) or len(point)!=2 or
        any(type(value) not in (int,float) for value in point) for point in draft):
      raise ModelError(f'{cp}.draft must contain coordinate pairs.')


def load_model(text,*,notices=None):
 from frame_geometry import ModelError
 def unique_fields(pairs):
  obj={}
  for key,v in pairs:
   if key in obj:raise ModelError(f'Duplicate JSON field {key}.')
   obj[key]=v
  return obj
 try:m=json.loads(text,object_pairs_hook=unique_fields)
 except ModelError:raise
 except (ValueError,TypeError,RecursionError) as e:raise ModelError('This is not a valid JSON model file.') from e
 if not isinstance(m,dict) or m.get('schema')!=SCHEMA:raise ModelError('Expected a Frame Load Analyzer model with schema '+SCHEMA)
 if m.get('units')!='in-lbf-psi':raise ModelError('This model must use inches, lbf and psi.')
 for name in ['beams','coils','rods','pins','blocks','loads']:
  if not isinstance(m.get(name),list):raise ModelError('Missing/invalid '+name+' list.')
  if any(not isinstance(q,dict) or not isinstance(q.get('id'),str) for q in m[name]):raise ModelError('Every '+name+' object needs a text ID.')
  if len({q['id'] for q in m[name]})!=len(m[name]):raise ModelError('IDs must be unique within '+name+'.')
 # Reject unreasonable payloads before performing any geometry/FE work.
 if any(len(m[k])>300 for k in ['coils','rods','blocks','loads']) or len(m['pins'])>20:raise ModelError('Too many objects in this model.')
 def finite(obj):
  if isinstance(obj,dict):return all(finite(x) for x in obj.values())
  if isinstance(obj,list):return all(finite(x) for x in obj)
  if isinstance(obj,(int,float)):return math.isfinite(obj)
  return isinstance(obj,(str,bool,type(None)))
 try:
  if not finite(m):raise ModelError('All numeric inputs must be finite.')
 except (OverflowError,RecursionError) as e:raise ModelError('Saved data exceed the supported numeric or nesting limits.') from e
 _validate_saved_controls(m)
 if 'method' in m['analysis'] or 'simple' in m['analysis']:
  from simple_config import validate_config
  validate_config(m)
 # The previous automatic placement used the unrotated bar's thickness.
 # Rebuild explicit automatic offsets in saved designs, including when the
 # model is loaded directly into Python without running the UI.
 for beam in m['beams']:
  placement=beam.get('bar_placement')
  if beam['section_type']!='Section + flat bar' or len(beam['components'])!=2:continue
  if placement not in ('Above main shape','Below main shape'):continue
  main,bar=beam['components']
  if bar['shape']!='Flat bar':raise ModelError(f"{beam['id']} needs a flat bar as its second component.")
  if any(c.get(k) is None for c in (main,bar) for k in ('shape','h','w')) or main.get('t') is None:continue
  if any(c.get('rotation',0) is None for c in (main,bar)):continue
  offset=automatic_bar_offset(main,bar,placement)
  if bar.get('dy') is None or not math.isclose(offset,bar['dy'],rel_tol=0.,abs_tol=1e-12):
   msg=f"{beam['id']} automatic bar offset updated from {bar.get('dy')} to {offset:g} in using the rotated section. Review the section before calculating."
   if notices is None:
    import warnings
    warnings.warn(msg,UserWarning,stacklevel=2)
   else:notices.append(msg)
   bar['dy']=offset
 return m


def incomplete_inputs(model,geometry_only=False):
 """Report missing entries while retaining None as distinct from a valid zero."""
 errors=[]
 def require(obj,keys,label):
  missing=[key for key in keys if obj.get(key) is None]
  if missing:errors.append(label+' — enter '+', '.join(missing)+'.')
 if not model['beams']:errors.append('Add at least one beam layer.')
 if not geometry_only:
  for name,material in model['materials'].items():require(material,['E','nu','density','Fy','Fu'],name+' material')
  require(model['loading'],['coil_weight','frames','factor'], 'Loading')
  if not model['loading'].get('equal_frames',True):require(model['loading'],['frame_share'],'Frame weight share')
 analysis=model.get('analysis',{})
 coupled=analysis.get('coupled_bending',False)
 for b in model['beams']:
  require(b,['x','y','length','section_type'],b['name'])
  if b.get('section_type')=='Custom properties':
   keys=['A','I','ctop','cbottom','width','As']
   if coupled:keys+=['Iyy','Izy','cleft','cright']+(['Asz'] if analysis.get('timoshenko',True) else [])
   require(b['manual'],keys,b['name']+' section properties')
   continue  # Legacy drafts may retain inactive components from another preset.
  for i,c in enumerate(b.get('components',[]),1):
   if c['shape']=='Custom draw':
    if not c.get('drawing'):errors.append(b['name']+' — draw a closed section.')
   else:require(c,['shape','h','w']+([] if c['shape']=='Flat bar' else ['t'])+(['rotation'] if 'rotation' in c else []),b['name']+f' component {i}')
   require(c,['dy','dz'],b['name']+f' component {i} offsets')
   if 'length' in c:require(c,['start','length'],b['name']+f' component {i} extent')
  if b.get('section_type')=='Section + flat bar' and 'bar_placement' in b:require(b,['bar_placement'],b['name'])
 for key,fields in [('coils',['x','y','r']),('rods',['x','diameter','tpi','weld','nut']),
                    ('pins',['x','diameter','beam']),('blocks',['x','y','z','height','depth','length','beam'])]:
  for obj in model[key]:require(obj,fields,obj.get('name',obj['id']))
 if not geometry_only:
  for c in model['coils']:
   if c.get('share',1.) is None:errors.append(c['name']+' — enter the relative weight share in Loading.')
 for r in model['rods']:
  if not r.get('auto_length',True):require(r,['free_length'],r['name'])
  if r.get('manual_seats',False):require(r,['weld_y','nut_y'],r['name']+' attachment seats')
 for q in model.get('loads',[]):require(q,['beam','kind','x','value']+(['end'] if q.get('kind')=='Uniform' else []),q['name'])
 if coupled and not analysis.get('free_lateral',True):
  constraints=analysis.get('lateral_constraints',[])
  if not constraints:errors.append('Add a lateral constraint or select Free to bend sideways.')
  for q in constraints:require(q,['beam','x','kind'],q['id']+' lateral constraint')
 return errors
