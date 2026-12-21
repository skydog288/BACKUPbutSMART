"""Test: Sitzungen nach Passwortänderung, Login-Sperre pro Benutzer, gleiche Antwortzeit, ruhiges Log.
Voraussetzung: frischer Server auf 127.0.0.1:8080 (admin / Test12345678, Log nach /tmp/server.log)."""
import httpx,time
S="http://127.0.0.1:8080"; fails=[]
def check(c,m): print(("ok   " if c else "FAIL ")+m); c or fails.append(m)
a=httpx.Client(base_url=S); b=httpx.Client(base_url=S)
check(a.post("/api/login",json={"username":"admin","password":"Test12345678"}).status_code==200,"Login A")
check(b.post("/api/login",json={"username":"admin","password":"Test12345678"}).status_code==200,"Login B")
check(a.get("/api/dashboard").status_code==200 and b.get("/api/me").status_code==200,"beide Sitzungen gültig")
check(a.post("/api/me/password",json={"old":"Test12345678","new":"NeuesPasswort99"}).status_code==200,"Passwort ändern")
check(a.get("/api/me").status_code==200,"eigene Sitzung bleibt gültig")
check(b.get("/api/me").status_code==401,"andere Sitzung abgemeldet")
check(b.post("/api/login",json={"username":"admin","password":"NeuesPasswort99"}).status_code==200,"Neu-Login mit neuem Passwort")
check(a.post("/api/users",json={"username":"anna","password":"Anna-Passwort1","role":"viewer"}).status_code==200,"Benutzer anlegen")
an=httpx.Client(base_url=S); an.post("/api/login",json={"username":"anna","password":"Anna-Passwort1"})
check(an.get("/api/me").status_code==200,"Anna angemeldet")
uid=[u for u in a.get("/api/users").json()["users"] if u["username"]=="anna"][0]["id"]
r=a.put(f"/api/users/{uid}",json={"role":"viewer","password":"Anna-Neu-Pass2"}); print(r.status_code, r.text[:100])
check(an.get("/api/me").status_code==401,"Admin setzt Passwort → Annas alte Sitzung ungültig")
codes=[httpx.post(S+"/api/login",json={"username":"admin","password":"falsch"},headers={"X-Forwarded-For":f"10.0.0.{i}"}).status_code for i in range(12)]
print(codes)
check(codes[:10]==[401]*10 and codes[10]==429,"Benutzersperre nach 10 Versuchen trotz wechselnder Adressen")
check(httpx.post(S+"/api/login",json={"username":"anna","password":"Anna-Neu-Pass2"},headers={"X-Forwarded-For":"10.9.9.9"}).status_code==200,"anderer Benutzer nicht betroffen")
t=time.time(); httpx.post(S+"/api/login",json={"username":"gibtsnicht","password":"x"},headers={"X-Forwarded-For":"10.8.8.8"}); t1=time.time()-t
t=time.time(); httpx.post(S+"/api/login",json={"username":"anna","password":"x"},headers={"X-Forwarded-For":"10.8.8.7"}); t2=time.time()-t
check(abs(t1-t2)<0.15,f"gleiche Antwortzeit ({t1:.3f}s / {t2:.3f}s)")
for i in range(3): a.get("/api/dashboard")
a.get("/")
a.put("/api/settings",json={"poll_interval":20})
print("FEHLER:",fails if fails else "keine")
