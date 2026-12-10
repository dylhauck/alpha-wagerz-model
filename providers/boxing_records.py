"""Optional licensed boxing record and sanctioning-body ranking adapter."""
import os
from datetime import datetime,timezone,timedelta
import requests
from providers.ufc.markets import norm

BODIES=("wbc","wba","ibf","wbo")
BASE="https://api.boxingapi.net/v1"
def pages(endpoint,**params):
    key=os.environ.get("BOXING_DATA_API_KEY")
    if not key:raise RuntimeError("BOXING_DATA_API_KEY not configured")
    for page in range(1,101):
        r=requests.get(BASE+endpoint,headers={"Authorization":"Bearer "+key},params={**params,"page":page,"per_page":50},timeout=(5,20))
        r.raise_for_status()
        data=r.json()
        if not isinstance(data.get("data"),list):raise ValueError("Invalid boxing data response")
        yield from data["data"]
        if not data.get("meta",{}).get("next_page"):return
    raise ValueError("Boxing pagination limit reached")

def rankings(body,women):
    out=[]
    for group in pages("/rankings",body=body,women=str(women).lower()):
        if group.get("body")!=body or group.get("women") is not women:continue
        division=group.get("division")
        month=group.get("month")
        if not division or not month:continue
        label=("Women's " if women else "Men's ")+division.replace("-"," ").title()
        champion=group.get("champion")
        entries=[dict(champion,rank=0)] if isinstance(champion,dict) else []
        entries+=group.get("entries") or []
        for e in entries:
            if not isinstance(e,dict) or not e.get("name") or not e.get("id") or type(e.get("rank"))!=int or e["rank"]<0:continue
            out.append({"body":body.upper(),"gender":"women" if women else "men","division":label,"rank":e["rank"],"name":e["name"],"provider_id":e["id"],"month":month,"url":"https://boxingapi.net/rankings","source":"Boxing Data API sanctioning-body list"})
    if not out:raise ValueError("Empty ranking list")
    return out

def profile(name,gender=None):
    matches=[p for p in pages("/fighters",q=name) if norm(p.get("name"))==norm(name) and "professional" in (p.get("kinds") or []) and (gender is None or p.get("sex")=={"men":"male","women":"female"}.get(gender))]
    if len(matches)!=1:return None
    p=matches[0];rec=p.get("record") or {}
    if not all(type(rec.get(k))==int and rec[k]>=0 for k in ("wins","losses","draws")):return None
    record={k:rec[k] for k in ("wins","losses","draws")}
    physical={}
    for k in ("height","reach"):
        v=p.get(k+"_cm")
        try:
            v=float(v)
            if 100<=v<=260:physical[k+"_in"]=round(v/2.54,1)
        except (ValueError,TypeError):pass
    if p.get("stance"):physical["stance"]=p["stance"]
    if p.get("born"):physical["dob"]=p["born"]
    return {"career_record":record,"career_record_source":"Boxing Data API professional record","provider_id":p["id"],"physical":physical,"gender":{"male":"men","female":"women"}.get(p.get("sex")),"country":p.get("country"),"profile_updated_at":datetime.now(timezone.utc).isoformat()}

def refresh(read,save,fighters,upcoming):
    old=read("official_rankings.json",{"rankings":[]})
    cache=read("career_profiles.json",{})
    if not os.environ.get("BOXING_DATA_API_KEY"):
        print("Boxing rankings and career enrichment skipped: BOXING_DATA_API_KEY missing",flush=True)
        return
    for body in BODIES:
        for women in (False,True):
            try:
                new=rankings(body,women)
                old["rankings"]=[r for r in old["rankings"] if not(r["body"]==body.upper() and r["gender"]==("women" if women else "men"))]+new
            except (requests.RequestException,ValueError,RuntimeError) as e:
                print("Boxing rankings unavailable",body,women,type(e).__name__,flush=True)
    save("official_rankings.json",old)
    targets={}
    for f in upcoming.values():
        for side in ("a","b"):
            fid=f["fighter_"+side+"_id"];targets[fid]=(f["fighter_"+side],f.get("gender"),f.get("weight_class"))
    for row in old["rankings"]:
        targets.setdefault(norm(row["name"]),(row["name"],row["gender"],row["division"]))
    now=datetime.now(timezone.utc);budget=40
    for fid,(name,gender,division) in targets.items():
        p=cache.get(fid)
        try:fresh=p and now-datetime.fromisoformat(p["profile_updated_at"])<timedelta(days=7)
        except (KeyError,ValueError):fresh=False
        if not fresh and budget:
            budget-=1
            try:
                new=profile(name,gender)
                if new:cache[fid]=p=new
            except requests.RequestException as e:
                print("Boxing profile request unavailable",type(e).__name__,flush=True)
                if e.response is not None and e.response.status_code in (401,403,429):budget=0
            except (ValueError,RuntimeError):pass
        if p:
            row=fighters.setdefault(fid,{"id":fid,"name":name,"rating":None,"wins":None,"losses":None,"other":None,"history":[],"stats":{},"physical":{}})
            row["physical"].update(p["physical"])
            row.update({k:v for k,v in p.items() if k!="physical" and v is not None})
            if division and not row.get("weight_class"):row["weight_class"]=division
    save("career_profiles.json",cache)
