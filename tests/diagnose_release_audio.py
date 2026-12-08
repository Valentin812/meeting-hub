import os, sys, time, subprocess, tempfile, wave
from pathlib import Path
import numpy as np
sys.path.insert(0, os.getcwd())
import recorder
import ctypes as c
from appmute import _call, _guid, _release
c.windll.ole32.CoInitializeEx(None, 0)
enum, dev, vol = c.c_void_p(), c.c_void_p(), c.c_void_p()
clsid = _guid("BCDE0395-E52F-467C-8E3D-C4579291692E")
iid = _guid("A95664D2-9614-4F35-A746-DE8DB63617E6")
hr = c.windll.ole32.CoCreateInstance(c.byref(clsid), None, 23, c.byref(iid), c.byref(enum))
assert hr >= 0, hr
try:
    _call(enum, 4, (c.c_int,c.c_int,c.POINTER(c.c_void_p)), 0, 1, c.byref(dev))
    iv = _guid("5CDF2C82-841E-4546-9722-0CF74078229A")
    _call(dev,3,(c.POINTER(type(iv)),c.c_ulong,c.c_void_p,c.POINTER(c.c_void_p)),c.byref(iv),23,None,c.byref(vol))
    mute, level = c.c_int(), c.c_float()
    _call(vol,15,(c.POINTER(c.c_int),),c.byref(mute))
    _call(vol,9,(c.POINTER(c.c_float),),c.byref(level))
    print("ENDPOINT BEFORE",mute.value,level.value,flush=True)
    _call(vol,14,(c.c_int,c.c_void_p),0,None)
    _call(vol,7,(c.c_float,c.c_void_p),1.0,None)
finally:
    _release(vol); _release(dev); _release(enum)
tone = subprocess.Popen([sys.executable, "tests/play_tone.py", "40"])
try:
    time.sleep(2)
    for backend in (recorder.AutoBackend, recorder.SoundcardBackend):
        rec = recorder.AudioRecorder(Path(tempfile.mkdtemp()), backend=backend())
        rec.start()
        for i in range(16):
            time.sleep(.5)
            print(backend.__name__, i, rec.health(), flush=True)
        result = rec.stop()
        with wave.open(str(result["path"])) as f:
            a = np.frombuffer(f.readframes(f.getnframes()), dtype="<i2").reshape(-1,2)
        print("RESULT", backend.__name__, np.abs(a.astype(np.int32)).max(axis=0), result, flush=True)
finally:
    tone.terminate()
    tone.wait()
