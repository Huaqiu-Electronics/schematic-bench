"""Model-independent v7 scoring with multiplicity-preserving continuous penalties."""

from collections import defaultdict
from difflib import SequenceMatcher
import math

from .observable import match_components, drawn_reference, ports, visible_component_text
from .document import visible_property
from .similarity import visually_equivalent_identifier


POLICY = 'image-observable-single-sheet-v7'
CURVE_STEEPNESS = 5.0


def nonlinear(quality, steepness=CURVE_STEEPNESS):
    """Continuous on [0,1], with exact endpoints and a steep fall near 1."""
    q = max(0.0, min(1.0, float(quality)))
    floor = math.exp(-steepness)
    return max(0.0, (math.exp(-steepness * math.sqrt(1-q))-floor)/(1-floor))


def balanced_quality(qualities):
    values = list(qualities)
    return 1-math.sqrt(sum((1-q)**2 for q in values)/len(values)) if values else 1.0


def native_quality(reference, candidate, check, shapes, allow_variants=True):
    aa,bb,pairs,missing,extra = match_components(reference,candidate)
    correspondences=defaultdict(list)
    for row in check['pin_correspondence']: correspondences[row['reference_ref']].append(row)
    records=[]
    for ref_a,ref_b in pairs:
        a,b=aa[ref_a],bb[ref_b]
        texts=visible_component_text(b)
        reference_quality=float(not drawn_reference(a) or ref_a in texts)
        values={s.value for s in a if visible_property(s.properties.get('Value')) and s.value.strip() not in {'','~'}}
        value_scores=[]
        for text in values:
            quality=max((1.0 if text==t or (allow_variants and visually_equivalent_identifier(text,t)) else
                         min(SequenceMatcher(None,text,t,autojunk=False).ratio(),SequenceMatcher(None,t,text,autojunk=False).ratio()) for t in texts),default=0.0)
            value_scores.append(quality)
        count_a,count_b=len(ports(a)),len(ports(b))
        identity=2*len(correspondences[ref_a])/(count_a+count_b) if count_a+count_b else 1.0
        semantic=min([reference_quality,identity,*value_scores])
        shape=shapes.get(ref_a,{}).get('foreground_f1',0.0)
        records.append({'ref':ref_a,'candidate_ref':ref_b,'semantic_quality':semantic,'shape_quality':shape,'quality':min(semantic,shape)})
    records.extend({'ref':r,'quality':0.0,'reason':'missing_component'} for r in missing)
    records.extend({'ref':r,'quality':0.0,'reason':'extra_component'} for r in extra)
    return balanced_quality(r['quality'] for r in records), records


def position_quality(reference, candidate, check, tolerance_mm):
    aa,bb,pairs,missing,extra=match_components(reference,candidate)
    groups=defaultdict(list)
    for row in check['pin_correspondence']:
        excess=max(0.0,row['maximum_position_error_mm']-tolerance_mm)/tolerance_mm
        groups[row['reference_ref']].append(math.exp(-excess**2))
    records=[]
    for ref_a,ref_b in pairs:
        expected=max(len(ports(aa[ref_a])),len(ports(bb[ref_b])))
        values=groups[ref_a]+[0.0]*max(0,expected-len(groups[ref_a]))
        records.append({'ref':ref_a,'quality':balanced_quality(values)})
    records.extend({'ref':r,'quality':0.0} for r in missing+extra)
    return balanced_quality(r['quality'] for r in records),records


def path_quality(check, reference_nc=0, candidate_nc=0):
    squared,count=0.0,0
    for path in check.get('paths',{}).values():
        for key in ('reference_to_candidate','candidate_to_reference'):
            direction=path[key]
            squared+=direction.get('squared_soft_error_sum',0.0)
            count+=direction['samples']
    q=1-math.sqrt(squared/count) if count else 1.0
    nc_issues=[i for i in check.get('issues',[]) if i['message'].startswith('no_connect:')]
    if nc_issues:
        bad=sum(abs(i.get('reference_count',0)-i.get('candidate_count',0)) or 1 for i in nc_issues)
        q=min(q,max(0.0,1-bad/max(1,reference_nc,candidate_nc)))
    return max(0.0,q)


def scoring_description():
    return {'policy':POLICY,'nonlinear_items':['native','electrical_positions','electrical_paths'],
            'formula':'(exp(-5*sqrt(1-q))-exp(-5))/(1-exp(-5))','steepness':5.0,
            'pooling':'q = 1 - RMS(1 - per-component quality); components have equal weight',
            'curve_examples':{str(q):nonlinear(q) for q in (1,.999,.99,.95,.9,.5,0)},
            'local_shape_tolerance_mm':0.254,'local_shape_minimum_f1':0.9,
            'candidate_duplicates':'retain every component/pin occurrence; unmatched occurrences have quality 0 before RMS pooling',
            'connectivity_quality':'pair_f1 * endpoint_inventory_f1; ambiguous candidate endpoints become unmatched occurrences, never guessed or merged',
            'model_identity_used':False}
