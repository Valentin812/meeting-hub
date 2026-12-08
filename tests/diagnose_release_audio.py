import os, sys, time, subprocess, tempfile, wave
from pathlib import Path
import numpy as np
sys.path.insert(0, os.getcwd())
import recorder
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
