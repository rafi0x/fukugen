#!/bin/bash
S=${E2E_DIR:-/tmp/fukugen-e2e}; mkdir -p $S/cfg/glib-2.0/settings $S/home-e2e
export GSETTINGS_BACKEND=keyfile XDG_CONFIG_HOME=$S/cfg
printf "[org/gnome/shell]\nenabled-extensions=['fukugen@fkg.local']\ndisable-user-extensions=false\n[org/gnome/mutter]\nworkspaces-only-on-primary=false\ndynamic-workspaces=true\n" > $S/cfg/glib-2.0/settings/keyfile
unset WAYLAND_DISPLAY DISPLAY
gnome-shell --headless --wayland --no-x11 --virtual-monitor 1280x720 --virtual-monitor 720x1280 > $S/shell.log 2>&1 &
SP=$!
for i in $(seq 1 30); do gdbus call --session --dest local.fkg.FukugenShell --object-path /local/fkg/FukugenShell --method local.fkg.FukugenShell.GetWindows >/dev/null 2>&1 && break; sleep 1; done
WD=$(grep -o "Wayland display name '[^']*'" $S/shell.log | cut -d"'" -f2); echo "wayland=$WD"
export WAYLAND_DISPLAY=$WD GDK_BACKEND=wayland
HOME=$S/home-e2e python3 ~/Desktop/fukugen/daemon/fukugen.py > $S/daemon.log 2>&1 &
DP=$!; sleep 2
ptyxis --new-window -d /usr -s >/dev/null 2>&1 & P1=$!; sleep 3
ptyxis --new-window -d /var -s >/dev/null 2>&1 & P2=$!; sleep 3
gnome-text-editor >/dev/null 2>&1 & P3=$!; sleep 4
cat > $S/w.py <<'PY'
import json, subprocess, sys
def g(m, *a):
    r = subprocess.run(["gdbus","call","--session","--dest","local.fkg.FukugenShell","--object-path","/local/fkg/FukugenShell","--method","local.fkg.FukugenShell."+m,*a],capture_output=True,text=True)
    return r.stdout.strip()
def windows():
    out = g("GetWindows"); return json.loads(out[2:-3].replace("\\'","'"))
def show(label):
    d = windows(); print("==", label, "monitors:", [(m["index"],m["x"],m["y"],m["w"],m["h"]) for m in d["monitors"]])
    for w in d["windows"]:
        print(" ", w["id"], w["app_id"], repr(w["title"][:25]), "ws", w["workspace"], "mon", w["monitor"], (w["x"],w["y"],w["w"],w["h"]))
if sys.argv[1] == "show": show(sys.argv[2])
if sys.argv[1] == "arrange":
    d = windows(); mons = d["monitors"]
    plan = [(0,0,50,60,600,400),(1,2,20,30,600,800),(0,1,300,200,500,300)]
    pairs = sorted(zip(d["windows"], plan), key=lambda p: p[1][1])   # create workspaces in ascending order
    for w,(mi,ws,x,y,ww,hh) in pairs:
        m = mons[mi]
        spec = dict(id=w["id"],workspace=ws,monitor=mi,x=m["x"]+x,y=m["y"]+y,w=ww,h=hh,maximized=False,fullscreen=False)
        print("place", g("PlaceWindow", "'"+json.dumps(spec)+"'"))
PY
python3 $S/w.py show before-arrange
python3 $S/w.py arrange; sleep 2
python3 $S/w.py show arranged
echo "== save"; fukugen save
cp $S/home-e2e/.local/state/fukugen/current.json $S/before.json
kill $P1 $P2 $P3 2>/dev/null; pkill -P $P1 2>/dev/null; sleep 3
python3 $S/w.py show after-kill
echo "== restore"; fukugen restore current
sleep 45
python3 $S/w.py show after-restore
cat $S/home-e2e/.local/state/fukugen/last-restore-report.txt
echo "== daemon log"; grep -E "launch|placed|restore report" $S/daemon.log
echo "== ASSERT"
grep -q "cwd=/usr -> ws0 mon0 (50,60,600,400)" $S/daemon.log && grep -q "cwd=/var -> ws2 mon1" $S/daemon.log && echo "PASS cwd<->geometry" || echo "FAIL cwd<->geometry"
kill $DP $SP 2>/dev/null
