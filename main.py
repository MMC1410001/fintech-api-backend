import json
import logging
import os
import sys
import threading
import uuid

from dotenv import load_dotenv
from flask import Flask, jsonify, make_response, request
from flask_cors import CORS
from livekit import api
from livekit.agents import WorkerOptions, cli

from agent import entrypoint
from shared_utils import derive_name_from_email, is_placeholder_email, redact_email

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger("1f-backend")

load_dotenv(".env.local")
load_dotenv(".env", override=False)

LIVEKIT_API_KEY = os.getenv("LIVEKIT_API_KEY")
LIVEKIT_API_SECRET = os.getenv("LIVEKIT_API_SECRET")

flask_app = Flask(__name__)
CORS(flask_app, resources={r"*": {"origins": "*"}})


@flask_app.route("/getToken", methods=["GET", "OPTIONS"])
def get_token():
    if request.method == "OPTIONS":
        response = make_response()
        response.headers["Access-Control-Allow-Origin"] = "*"
        response.headers["Access-Control-Allow-Methods"] = "GET,OPTIONS"
        response.headers["Access-Control-Allow-Headers"] = "Content-Type,Authorization"
        return response

    if not LIVEKIT_API_KEY or not LIVEKIT_API_SECRET:
        response = jsonify({"error": "LiveKit credentials not configured"})
        response.headers["Access-Control-Allow-Origin"] = "*"
        return response, 500

    identity = request.args.get("identity", f"user-{uuid.uuid4()}")
    name = request.args.get("name")
    raw_email = (
        request.args.get("email")
        or request.args.get("userEmail")
        or request.args.get("user_email")
        or ""
    ).strip()
    if raw_email and is_placeholder_email(raw_email):
        logger.warning("[TOKEN] Placeholder email rejected")
        return (
            jsonify(
                {
                    "error": "EMAIL_INVALID",
                    "message": "Please provide a valid email.",
                }
            ),
            400,
        )
    email = raw_email
    if not name or name == "User":
        name = derive_name_from_email(email) or "User"
    room_name = request.args.get("room") or f"room-{uuid.uuid4().hex[:8]}"

    token = (
        api.AccessToken(LIVEKIT_API_KEY, LIVEKIT_API_SECRET)
        .with_identity(identity)
        .with_name(name)
        .with_grants(
            api.VideoGrants(
                room_join=True,
                room=room_name,
                can_publish=True,
                can_subscribe=True,
                can_publish_data=True,
            )
        )
    )
    logger.info(
        "[TOKEN] identity=%s name=%s email=%s",
        identity,
        name,
        redact_email(email) or "(missing)",
    )

    token.with_metadata(json.dumps({"email": email, "name": name}))
    jwt = token.to_jwt()

    response = jsonify(
        {
            "room": room_name,
            "token": jwt,
            "email": email,
            "identity": identity,
            "name": name,
        }
    )
    response.headers["Access-Control-Allow-Origin"] = "*"
    return response


def _run_flask_server() -> None:
    port = int(os.getenv("TOKEN_SERVER_PORT", os.getenv("FLASK_PORT", "8043")))
    flask_app.run(host="0.0.0.0", port=port, use_reloader=False)


def _start_flask_server() -> None:
    if any(arg in {"download-files", "download_files"} for arg in sys.argv[1:]):
        return
    thread = threading.Thread(target=_run_flask_server, daemon=True)
    thread.start()


if __name__ == "__main__":
    _start_flask_server()

    room_name = os.getenv("ROOM_NAME", "1f-room")
    agent_identity = os.getenv("AGENT_IDENTITY", f"1f-{uuid.uuid4().hex[:8]}")
    _ = (room_name, agent_identity)

    cli.run_app(
        WorkerOptions(
            entrypoint_fnc=entrypoint,
        )
    )
