"""Test audio : 3 bips sur le haut-parleur, enregistrement de 3 s avec le micro,
amplification automatique puis relecture."""
import math, struct, wave, subprocess, array

HP    = "plughw:CARD=MAX98357A,DEV=0"
MICRO = "plughw:CARD=Audio,DEV=0"
RATE  = 44100

VOLUME_BIP  = 0.2
VOLUME_VOIX = 0.6
GAIN_MAX    = 40


def bip(freq, duree=0.4, fichier="/tmp/bip.wav"):
    n = int(RATE * duree)
    with wave.open(fichier, "w") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(RATE)
        frames = bytearray()
        for i in range(n):
            env = min(1, i / 400, (n - i) / 400)
            v = int(32767 * VOLUME_BIP * env * math.sin(2 * math.pi * freq * i / RATE))
            frames += struct.pack("<hh", v, v)
        w.writeframes(frames)
    subprocess.run(["aplay", "-q", "-D", HP, fichier], check=True)


def amplifier(entree, sortie):
    with wave.open(entree) as w:
        params = w.getparams()
        data = array.array("h", w.readframes(w.getnframes()))
    pic = max(1, max(abs(x) for x in data))
    gain = min(GAIN_MAX, 32767 * VOLUME_VOIX / pic)
    print(f"   pic {pic} → gain x{gain:.1f}")
    data = array.array("h", (max(-32768, min(32767, int(x * gain))) for x in data))
    with wave.open(sortie, "w") as w:
        w.setparams(params)
        w.writeframes(data.tobytes())


print("🔊 Test des bips...")
for f in (440, 660, 880):
    print(f"   {f} Hz")
    bip(f)

print("🎙️ Parle pendant 3 secondes...")
subprocess.run(["arecord", "-q", "-D", MICRO, "-f", "S16_LE", "-r", "16000",
                "-c", "1", "-d", "3", "/tmp/micro.wav"], check=True)

print("🎚️ Amplification...")
amplifier("/tmp/micro.wav", "/tmp/micro_fort.wav")

print("🔁 Lecture de l'enregistrement...")
subprocess.run(["aplay", "-q", "-D", HP, "/tmp/micro_fort.wav"], check=True)

print("✅ Test terminé")
