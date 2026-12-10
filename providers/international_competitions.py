"""Normalize provider competition phases without mixing distinct leagues or genders."""
import re
def excluded_age_or_amateur(value):
    s=str(value or "").lower()
    return bool(re.search(r"\b(?:u[- ]?\d{1,2}|under[- ]?\d{1,2}|youth|junior[s]?|juvenil|cadet[s]?|academy|amateur|school|college|university|ncaa|reserve[s]?|development|3x3|3-on-3)\b",s))
def competition_name(value):
    s=str(value or "").strip()
    # Strip only phase suffixes; retain division, country, and gender.
    phase=r"(?:group\s+[a-z0-9]+|gr\.?\s+[a-z0-9]+|conference\s+.+|play[- ]?offs?\b.*|knockout\b.*|placement\b.*|qualification\b.*|qualifying\b.*|pre[- ]?qualif\w*\b.*|main round\b.*|regular season\b.*|championship round\b.*|relegation round\b.*|climax series\b.*|finals?\b.*|semi[- ]?finals?\b.*|quarter[- ]?finals?\b.*)"
    while True:
        n=re.sub(r"(?:,\s*|\s+-\s+|\s+)"+phase+r"$","",s,flags=re.I).strip(" ,-")
        if n==s or not n:break
        s=n
    return s
def basketball_gender(row):
    v=(str(row.get("name",""))+" "+str(row.get("slug",""))).lower()
    if re.search(r"women|female|femen|femin|frauen|damen|ladies|wcba|wkbl|wnbl|wleague|w-league|w-basketball|\bwbb\b",v):return "Women"
    return "Men"
