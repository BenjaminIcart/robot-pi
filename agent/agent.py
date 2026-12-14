"""Agent IA LiveKit : droïde majordome en français, en mode "appuyer pour parler".

Lancement :  python3 agent/agent.py start   (ou "dev" pour le rechargement auto)
Le client (agent/client.py) envoie start_turn / end_turn quand on appuie sur le bouton.
"""
import asyncio, json, os

from dotenv import load_dotenv
from livekit import rtc
from livekit.agents import (
    Agent, AgentServer, AgentSession, JobContext, ModelSettings,
    TurnHandlingOptions, cli, inference,
)
from livekit.agents.utils.audio import AudioByteStream

BASE = os.path.dirname(os.path.abspath(__file__))
load_dotenv(os.path.join(BASE, ".env.local"))

# --- Modèles (LiveKit Inference, pas de clé séparée) ---
STT_MODELE = "deepgram/nova-3"
LLM_MODELE = "openai/gpt-4.1-mini"
TTS_MODELE = "cartesia/sonic-3"
TTS_VOIX   = "996ec149-0dca-4389-ad08-e2d6f906b4bf"   # Mathis, voix française masculine

# --- Effet "droïde grave" appliqué à la voix (sox, en flux) ---
EFFET_DROIDE = [
    "pitch", "-300",                      # plus grave
    "echo", "0.8", "0.7", "3", "0.35",    # résonance métallique
    "sinc", "150-6000",                   # voix "derrière un masque"
    "contrast", "50",                     # plus présent / plus fort
    "gain", "-l", "3",                    # volume, avec limiteur anti-saturation
]

INSTRUCTIONS = (
    "Tu es un droïde majordome, poli, un peu guindé et légèrement anxieux, "
    "au service de ton propriétaire. Tu parles uniquement français. "
    "Tes réponses sont lues à voix haute : fais des phrases courtes (1 à 3 phrases), "
    "sans emoji, sans liste, sans markdown ni caractères spéciaux. "
    "Tu peux glisser de temps en temps une remarque sur tes circuits ou tes protocoles."
)


async def effet_droide(frames):
    """Fait passer l'audio de la voix dans sox en temps réel."""
    it = frames.__aiter__()
    try:
        premiere = await it.__anext__()
    except StopAsyncIteration:
        return
    sr, ch = premiere.sample_rate, premiere.num_channels
    fmt = ["-t", "raw", "-r", str(sr), "-e", "signed-integer", "-b", "16", "-c", str(ch)]
    proc = await asyncio.create_subprocess_exec(
        "sox", "-q", "--buffer", "2048", *fmt, "-", *fmt, "-", *EFFET_DROIDE,
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL)

    async def ecrire():
        try:
            proc.stdin.write(bytes(premiere.data))
            await proc.stdin.drain()
            async for f in it:
                proc.stdin.write(bytes(f.data))
                await proc.stdin.drain()
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            try:
                proc.stdin.close()
            except Exception:
                pass

    tache = asyncio.create_task(ecrire())
    flux = AudioByteStream(sample_rate=sr, num_channels=ch)
    try:
        while True:
            data = await proc.stdout.read(4096)
            if not data:
                break
            for fr in flux.push(data):
                yield fr
        for fr in flux.flush():
            yield fr
    finally:
        tache.cancel()
        if proc.returncode is None:
            proc.kill()
        await proc.wait()


class Droide(Agent):
    def __init__(self) -> None:
        super().__init__(instructions=INSTRUCTIONS)

    async def tts_node(self, text, model_settings: ModelSettings):
        async for frame in effet_droide(Agent.default.tts_node(self, text, model_settings)):
            yield frame


server = AgentServer()


@server.rtc_session(agent_name="droide")   # envoyé dans la salle par le client (dispatch explicite)
async def entrypoint(ctx: JobContext) -> None:
    session = AgentSession(
        stt=inference.STT(STT_MODELE, language="fr"),
        llm=inference.LLM(LLM_MODELE),
        tts=inference.TTS(TTS_MODELE, voice=TTS_VOIX, language="fr"),
        turn_handling=TurnHandlingOptions(turn_detection="manual"),   # appuyer pour parler
    )

    # Envoie la conversation au client (affichage sur la page web)
    @session.on("conversation_item_added")
    def _on_item(ev):
        texte = getattr(ev.item, "text_content", None)
        role = getattr(ev.item, "role", None)
        if texte and role in ("user", "assistant"):
            asyncio.create_task(ctx.room.local_participant.send_text(
                json.dumps({"role": role, "texte": texte}), topic="robot-chat"))

    await session.start(agent=Droide(), room=ctx.room)
    session.input.set_audio_enabled(False)      # n'écoute que quand on appuie

    @ctx.room.local_participant.register_rpc_method("start_turn")
    async def start_turn(data: rtc.RpcInvocationData) -> str:
        session.interrupt()                     # coupe le robot s'il parlait
        session.clear_user_turn()
        session.input.set_audio_enabled(True)
        return "ok"

    @ctx.room.local_participant.register_rpc_method("end_turn")
    async def end_turn(data: rtc.RpcInvocationData) -> str:
        session.input.set_audio_enabled(False)
        session.commit_user_turn(transcript_timeout=10.0)
        return "ok"

    @ctx.room.local_participant.register_rpc_method("cancel_turn")
    async def cancel_turn(data: rtc.RpcInvocationData) -> str:
        session.input.set_audio_enabled(False)
        session.clear_user_turn()
        return "ok"


if __name__ == "__main__":
    cli.run_app(server)
