"""Prueba aislada de TikTok LIVE. No inicia el servidor de SandyCore."""
import argparse
import asyncio

from httpx import HTTPError
from websockets.exceptions import WebSocketException
from TikTokLive import TikTokLiveClient
from TikTokLive.client.errors import UserOfflineError, UserNotFoundError, TikTokLiveError
from TikTokLive.events import ConnectEvent, LiveEndEvent, FollowEvent, LikeEvent, GiftEvent, CommentEvent


async def listen(username, report=print):
    client = TikTokLiveClient(unique_id=username)
    client.add_listener(ConnectEvent, lambda _: report("Conectado"))
    client.add_listener(CommentEvent, lambda _: report("Comentario"))
    client.add_listener(GiftEvent, lambda event: report(f"Regalo ×{event.repeat_count}"))
    client.add_listener(LikeEvent, lambda event: report(f"Likes ×{event.count}"))
    client.add_listener(FollowEvent, lambda _: report("Nuevo seguidor"))
    client.add_listener(LiveEndEvent, lambda _: report("Directo finalizado"))
    try:
        await client.connect()
    except UserOfflineError:
        report("Sin directo activo")
    except UserNotFoundError:
        report("Usuario no encontrado")
    except (OSError, HTTPError, WebSocketException, TikTokLiveError):
        report("Error de conexión")
    finally:
        await client.disconnect(close_client=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("usuario", help="@usuario de TikTok")
    asyncio.run(listen(parser.parse_args().usuario))
