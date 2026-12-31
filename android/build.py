"""Builds DuoSpeaker.apk with the plain SDK tools (no Gradle, no Android Studio)."""
import shutil, subprocess, zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT, OUT = HERE.parent, HERE / "out"
TOOLS = ROOT / ".tools"
JDK = next((TOOLS / "jdk").glob("jdk*")) / "bin"
BT = next(p.parent for p in (TOOLS / "build").rglob("aapt2.exe"))
JAR = next((TOOLS / "platform").rglob("android.jar"))
KEY = ROOT / "signing.jks"  # keep: updates must be signed with the same key


def run(*a):
    subprocess.run([str(x) for x in a], check=True)


shutil.rmtree(OUT, ignore_errors=True)
for d in ("gen", "classes", "dex"):
    (OUT / d).mkdir(parents=True)
run(BT / "aapt2.exe", "compile", "--dir", HERE / "res", "-o", OUT / "res.zip")
run(BT / "aapt2.exe", "link", "-I", JAR, "--manifest", HERE / "AndroidManifest.xml", "--java", OUT / "gen",
    "-o", OUT / "base.apk", OUT / "res.zip")
run(JDK / "javac.exe", "-nowarn", "-Xlint:-options", "-source", "11", "-target", "11", "-encoding", "utf-8",
    "-classpath", JAR, "-d", OUT / "classes", *(HERE / "src").rglob("*.java"), *(OUT / "gen").rglob("*.java"))
run(JDK / "java.exe", "-cp", BT / "lib" / "d8.jar", "com.android.tools.r8.D8", "--release", "--min-api", "26",
    "--lib", JAR, "--output", OUT / "dex", *(OUT / "classes").rglob("*.class"))
with zipfile.ZipFile(OUT / "base.apk", "a", zipfile.ZIP_DEFLATED) as z:
    z.write(OUT / "dex" / "classes.dex", "classes.dex")
run(BT / "zipalign.exe", "-f", "4", OUT / "base.apk", OUT / "aligned.apk")
if not KEY.exists():
    run(JDK / "keytool.exe", "-genkeypair", "-keystore", KEY, "-storepass", "duospeaker", "-alias", "duo",
        "-keyalg", "RSA", "-keysize", "2048", "-validity", "10000", "-dname", "CN=DuoSpeaker")
run(JDK / "java.exe", "-jar", BT / "lib" / "apksigner.jar", "sign", "--ks", KEY, "--ks-pass", "pass:duospeaker",
    "--out", ROOT / "DuoSpeaker.apk", OUT / "aligned.apk")
print("built", ROOT / "DuoSpeaker.apk", (ROOT / "DuoSpeaker.apk").stat().st_size // 1024, "KB")
