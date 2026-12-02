"""Compare each component's visible glyph and nearby wire stubs at equal weight."""

import copy
from pathlib import Path
import re

import cv2
import numpy as np
import pymupdf

from .document import Document, hidden, placed_pin_geometry, symbol_point
from .electrical_geometry import geometry_document
from .observable import anchor, match_components
from .sexpr import Atom, child, children, unit_style, value


def _bounds(group, origin):
    points=[]
    for symbol in group:
        points.append(symbol.at)
        points.extend(p for pin in symbol.pins if not hidden(pin) for p in placed_pin_geometry(symbol,pin))
        for body in children(symbol.definition,'symbol'):
            us=unit_style(str(body[1]))
            if not us or us[0] not in (0,symbol.unit) or us[1] not in (0,symbol.style): continue
            def visit(node):
                if not isinstance(node,list) or not node:return
                if node[0] in {'pin','property'}:return
                if node[0] in {'text','text_box'} and (len(node)<2 or node[1] not in {'+','-','−'}):return
                if node[0] in {'xy','start','end','mid','center','at'} and len(node)>2:
                    try:points.append(symbol_point(symbol,(float(node[1]),float(node[2]))))
                    except (TypeError,ValueError):pass
                if node[0]=='circle':
                    center=child(node,'center');radius=value(node,'radius')
                    if center and radius:
                        x,y,r=float(center[1]),float(center[2]),float(radius)
                        points.extend(symbol_point(symbol,(x+dx*r,y+dy*r)) for dx,dy in ((-1,0),(1,0),(0,-1),(0,1)))
                for part in node:
                    if isinstance(part,list):visit(part)
            visit(body)
    return (min(p[0]-origin[0] for p in points),min(p[1]-origin[1] for p in points),
            max(p[0]-origin[0] for p in points),max(p[1]-origin[1] for p in points))


def _clip_segment(a,b,rect):
    x0,y0,x1,y1=rect;dx,dy=b[0]-a[0],b[1]-a[1];lo,hi=0.0,1.0
    for p,q in ((-dx,a[0]-x0),(dx,x1-a[0]),(-dy,a[1]-y0),(dy,y1-a[1])):
        if abs(p)<1e-12:
            if q<0:return None
        elif p<0:lo=max(lo,q/p)
        else:hi=min(hi,q/p)
        if lo>hi:return None
    return ((a[0]+lo*dx,a[1]+lo*dy),(a[0]+hi*dx,a[1]+hi*dy))


def build_atlases(reference,candidate,correspondence):
    aa,bb,pairs,_,_=match_components(reference,candidate)
    entries=[];x,y,row_height=4.0,4.0,0.0
    for ref_a,ref_b in pairs:
        origin_a=np.asarray(anchor(aa[ref_a]))
        # Only a local translation is removed for glyph comparison. Position
        # errors remain independently scored on the globally registered files.
        from .observable import ports
        pa,pb=ports(aa[ref_a]),ports(bb[ref_b]);deltas=[]
        for row in correspondence:
            if row['reference_ref']==ref_a:
                deltas.append(np.mean(pa[row['reference_pin']]['positions'],axis=0)-np.mean(pb[row['candidate_pin']]['positions'],axis=0))
        origin_b=origin_a-np.median(deltas,axis=0) if deltas else np.asarray(anchor(bb[ref_b]))
        ba,bc=_bounds(aa[ref_a],origin_a),_bounds(bb[ref_b],origin_b)
        bounds=[min(ba[0],bc[0])-1.5,min(ba[1],bc[1])-1.5,max(ba[2],bc[2])+1.5,max(ba[3],bc[3])+1.5]
        width,height=bounds[2]-bounds[0],bounds[3]-bounds[1]
        if x+width>300 and x>4:x=4;y+=row_height+4;row_height=0
        entries.append({'ref':ref_a,'candidate_ref':ref_b,'origin_reference':origin_a.tolist(),'origin_candidate':origin_b.tolist(),
                        'relative_bounds':bounds,'atlas_bounds':[x,y,x+width,y+height], 'atlas_origin':[x-bounds[0],y-bounds[1]]})
        x+=width+4;row_height=max(row_height,height)
    page_width=max([e['atlas_bounds'][2]+4 for e in entries]+[100]);page_height=y+row_height+4
    atlases={}
    for role,document,groups in [('reference',reference,aa),('candidate',candidate,bb)]:
        root=copy.deepcopy(geometry_document(document).root)
        placed=children(root,'symbol')
        root[:]=[n for n in root if not (isinstance(n,list) and n and n[0] in {'symbol','wire','bus','bus_entry','junction','no_connect','paper'})]
        root.append([Atom('paper'),'User',Atom(str(page_width)),Atom(str(page_height))])
        node_indices={id(s.node):i for i,s in enumerate(document.symbols)}
        by_ref={key:[placed[node_indices[id(s.node)]] for s in group] for key,group in groups.items()}
        wires=document.segments()
        for entry in entries:
            ref=entry['ref'] if role=='reference' else entry['candidate_ref']
            origin=entry['origin_'+role];destination=entry['atlas_origin']
            delta=[destination[i]-origin[i] for i in (0,1)]
            for node in by_ref[ref]:
                at=child(node,'at');at[1]=Atom(str(float(at[1])+delta[0]));at[2]=Atom(str(float(at[2])+delta[1]));root.append(node)
            bounds=entry['relative_bounds'];clip=[bounds[0]+origin[0],bounds[1]+origin[1],bounds[2]+origin[0],bounds[3]+origin[1]]
            for a,b in wires:
                segment=_clip_segment(a,b,clip)
                if segment:
                    root.append([Atom('wire'),[Atom('pts'),*[ [Atom('xy'),Atom(str(p[0]+delta[0])),Atom(str(p[1]+delta[1]))] for p in segment]],
                                 [Atom('stroke'),[Atom('width'),Atom('0')],[Atom('type'),Atom('default')]]])
        atlases[role]=Document.from_root(root,document.path,allow_duplicate_identities=document.allow_duplicate_identities)
    return atlases,entries


def compare_local_shapes(reference,candidate,correspondence,runtime,output,dpi=200,tolerance_mm=.254):
    output=Path(output);output.mkdir(parents=True,exist_ok=True)
    atlases,entries=build_atlases(reference,candidate,correspondence)
    pdfs={}
    for role,document in atlases.items():
        folder=output/role;folder.mkdir()
        pdfs[role]=runtime.render_electrical_geometry(document,folder)
    documents={role:pymupdf.open(path) for role,path in pdfs.items()}
    records={}
    try:
        for i,entry in enumerate(entries,1):
            images={}
            for role,pdf in documents.items():
                rect=pymupdf.Rect(*(v*72/25.4 for v in entry['atlas_bounds']))
                pix=pdf[0].get_pixmap(matrix=pymupdf.Matrix(dpi/72,dpi/72),clip=rect,colorspace=pymupdf.csGRAY,alpha=False)
                images[role]=np.frombuffer(pix.samples,dtype=np.uint8).reshape(pix.height,pix.width).copy()
            a,b=images['reference']<220,images['candidate']<220
            if a.shape!=b.shape:raise ValueError('Component atlas canvases differ')
            distance_a=cv2.distanceTransform((~a).astype(np.uint8),cv2.DIST_L2,cv2.DIST_MASK_PRECISE)
            distance_b=cv2.distanceTransform((~b).astype(np.uint8),cv2.DIST_L2,cv2.DIST_MASK_PRECISE)
            ma=a & (distance_b<=tolerance_mm*dpi/25.4+1e-6) if b.any() else np.zeros_like(a)
            mb=b & (distance_a<=tolerance_mm*dpi/25.4+1e-6) if a.any() else np.zeros_like(b)
            recall=float(ma.sum()/a.sum()) if a.any() else float(not b.any())
            precision=float(mb.sum()/b.sum()) if b.any() else float(not a.any())
            f1=2*recall*precision/(recall+precision) if recall+precision else 0.0
            overlay=np.full((*a.shape,3),255,np.uint8);overlay[a|b]=(100,100,100);overlay[a&~ma]=(45,45,220);overlay[b&~mb]=(45,160,30)
            prefix=f'{i:03d}-'+re.sub(r'[^A-Za-z0-9_.-]','_',entry['ref'])
            paths={}
            for role,image in [*images.items(),('overlay',overlay)]:
                path=output/f'{prefix}-{role}.png';cv2.imwrite(str(path),image);paths[role]=str(path)
            records[entry['ref']]={'ref':entry['ref'],'candidate_ref':entry['candidate_ref'],'foreground_f1':f1,'precision':precision,'recall':recall,
                                  'passed':f1>=.9,'tolerance_mm':tolerance_mm,'artifacts':paths,'comparison':'isolated electrical glyph plus clipped nearby wire stubs; local translation only; equal component weighting'}
    finally:
        for document in documents.values():document.close()
    return records
