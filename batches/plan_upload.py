"""Pick the next pins to upload to Pinterest without going over the 100 scheduled-pin limit.
Usage: python3 plan_upload.py scheduled.json [now_utc_iso]
scheduled.json: {"count": N, "times": ["2026-12-14T06:58", ...]}  (UTC, from Pinterest's scheduled pins)
Writes upload.csv, upload.b64 and upload_part1..N.txt (the base64 split into 4000-character parts) next to this script; prints a summary."""
import csv, json, sys, base64, datetime as dt, os
here=os.path.dirname(os.path.abspath(__file__))
sch=json.load(open(sys.argv[1]))
now=dt.datetime.fromisoformat(sys.argv[2]) if len(sys.argv)>2 else dt.datetime.utcnow()
import glob
H=None; body=[]
for f in sorted(glob.glob(os.path.join(here,'week*.csv'))):
    rows=list(csv.reader(open(f,encoding='utf-8'))); H=rows[0]; body+=rows[1:]
have=set(t[:16] for t in sch['times'])
cut=(now+dt.timedelta(minutes=45)).isoformat()[:16]
todo=sorted([r for r in body if r[6][:16]>cut and r[6][:16] not in have],key=lambda r:r[6])
free=max(0,100-sch['count'])
pick=todo[:free]
data=[H]+pick
import io
buf=io.StringIO(); csv.writer(buf).writerows(data)
raw=buf.getvalue().encode('utf-8')
open(os.path.join(here,'upload.csv'),'wb').write(raw)
b64=base64.b64encode(raw).decode()
open(os.path.join(here,'upload.b64'),'w').write(b64)
import glob as _g
for _f in _g.glob(os.path.join(here,'upload_part*.txt')): os.remove(_f)
parts=[b64[i:i+4000] for i in range(0,len(b64),4000)]
for i,c in enumerate(parts,1): open(os.path.join(here,f'upload_part{i}.txt'),'w').write(c)
print(json.dumps({'scheduled':sch['count'],'free':free,'still_to_schedule':len(todo),'uploading':len(pick),
  'videos':sum(r[1].endswith('.mp4') for r in pick),'first':pick[0][6] if pick else None,'last':pick[-1][6] if pick else None,
  'left_after':len(todo)-len(pick),'b64_chars':len(b64),'parts':len(parts),'rows_in_file':len(pick)}))
