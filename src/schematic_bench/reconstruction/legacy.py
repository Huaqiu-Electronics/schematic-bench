"""Lossless migration of single-sheet KiCad 6 instance selections."""

from pathlib import Path

from .sexpr import Atom, child, children, dumps, loads, value


def migrate_legacy_instances(path: Path):
    root = loads(path.read_text(encoding="utf-8-sig"))
    legacy = child(root, "symbol_instances")
    symbols = children(root, "symbol")
    if legacy is None or any(child(symbol, "instances") is not None for symbol in symbols):
        return None
    selections = {str(item[1]).rsplit("/", 1)[-1]: item for item in children(legacy, "path")}
    root_id = str(value(root, "uuid"))
    if not root_id:
        raise ValueError("Legacy schematic has no root UUID")
    preserved = []
    for symbol in symbols:
        symbol_id = str(value(symbol, "uuid"))
        if symbol_id not in selections:
            raise ValueError(f"Legacy instance selection missing for {symbol_id}")
        selection = selections[symbol_id]
        ref, unit = str(value(selection, "reference")), int(value(selection, "unit", 1))
        prop = next(p for p in children(symbol, "property") if p[1] == "Reference")
        if str(prop[2]) != ref or int(value(symbol, "unit", 1)) != unit:
            raise ValueError(f"Conflicting legacy instance selection for {symbol_id}")
        symbol.append([Atom("instances"), [Atom("project"), path.stem, [Atom("path"), "/" + root_id, [Atom("reference"), ref], [Atom("unit"), Atom(str(unit))]]]])
        preserved.append({"reference": ref, "unit": unit, "uuid": symbol_id})
    root.remove(legacy)
    path.write_text(dumps(root) + "\n", encoding="utf-8")
    return {"operation": "legacy_instance_table_to_per_symbol_project_paths", "symbol_count": len(preserved), "preserved_selections": preserved, "reason": "Preserve original unit selections during 10.0.7 force-resave; no electrical or geometric changes"}


def preserve_source_semantics(path: Path):
    """Bind explicit unit selections and legacy power names before resaving.

    This changes only the disposable working copy. It never globally aliases
    +3.3V and +3V3: the old power symbol's own hidden net name is authoritative.
    """
    root=loads(path.read_text(encoding='utf-8-sig'));events=[];modified=False
    root_id=str(value(root,'uuid'))
    if not root_id:raise ValueError('Schematic has no root UUID')
    selections=[]
    for symbol in children(root,'symbol'):
        ref=next(p[2] for p in children(symbol,'property') if p[1]=='Reference')
        unit=int(value(symbol,'unit',1));instances=child(symbol,'instances')
        if instances is None:
            instances=[Atom('instances')];symbol.append(instances)
        active=next((p for p in children(instances,'project') if str(p[1])==path.stem),None)
        if active is None:
            instances.append([Atom('project'),path.stem,[Atom('path'),'/'+root_id,[Atom('reference'),ref],[Atom('unit'),Atom(str(unit))]]])
            selections.append({'reference':ref,'unit':unit});modified=True
    if selections:events.append({'operation':'bind_explicit_source_units_to_working_project','selections':selections,'reason':'Prevent KiCad force-resave from resetting missing-project unit selections to 1'})
    effective_names={}
    for definition in children(child(root,'lib_symbols',[]),'symbol'):
        flag=child(definition,'power')
        if flag is None or len(flag)!=1:continue
        pins=[pin for body in children(definition,'symbol') for pin in children(body,'pin')]
        names={str(value(p,'name')) for p in pins if float(value(p,'length',0))==0}
        if len(pins)==1 and len(names)==1:
            name=next(iter(names))
            if name and name!='~':
                effective_names[str(definition[1])]=name
                prop=next((p for p in children(definition,'property') if p[1]=='Value'),None)
                if prop is not None and prop[2]!=name:
                    events.append({'operation':'preserve_legacy_power_effective_name','library_id':str(definition[1]),'stored_value':str(prop[2]),'effective_source_name':name})
                    prop[2]=name;modified=True
    for symbol in children(root,'symbol'):
        name=effective_names.get(str(value(symbol,'lib_id')))
        prop=next((p for p in children(symbol,'property') if p[1]=='Value'),None)
        if name and prop is not None and prop[2]!=name:prop[2]=name;modified=True
    if modified:path.write_text(dumps(root)+'\n',encoding='utf8')
    return events
