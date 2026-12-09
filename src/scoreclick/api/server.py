"""Full-stack server entrypoint serving ScoreClick FastAPI routes and built React SPA."""

from __future__ import annotations

import argparse
import os
import uvicorn
from sqlalchemy import text

from scoreclick.api.app import create_app
from scoreclick.core.services import open_services
from scoreclick.core.settings import load_settings


DEFAULT_PILOT_CENTRE = "ctr_pragati"
DEFAULT_SEED_MEMBERS = (
    ("tutor_anjali", DEFAULT_PILOT_CENTRE, "tutor"),
    ("owner_rajesh", DEFAULT_PILOT_CENTRE, "owner"),
    ("STU-104", DEFAULT_PILOT_CENTRE, "student"),
    ("STU-105", DEFAULT_PILOT_CENTRE, "student"),
)


def seed_default_memberships(db_engine: object) -> None:
    """Insert default Pragati Education centre and memberships idempotently for local full-stack runs."""
    with db_engine.begin() as conn:  # type: ignore[attr-defined]
        conn.execute(
            text(
                "INSERT INTO centres (centre_id, name, timezone) "
                "VALUES (:cid, 'Pragati Education', 'Asia/Kolkata') "
                "ON CONFLICT (centre_id) DO NOTHING"
            ),
            {"cid": DEFAULT_PILOT_CENTRE},
        )
        for actor_id, centre_id, role in DEFAULT_SEED_MEMBERS:
            conn.execute(
                text(
                    "INSERT INTO memberships (membership_id, actor_id, centre_id, role, active) "
                    "VALUES (:mid, :aid, :cid, :role, TRUE) "
                    "ON CONFLICT (centre_id, actor_id) DO NOTHING"
                ),
                {"mid": f"mem_{actor_id}_{centre_id}", "aid": actor_id, "cid": centre_id, "role": role},
            )


def build_runtime_app():
    env = dict(os.environ)
    env.setdefault("SCORECLICK_DEPLOYMENT_MODE", "local")
    env.setdefault("SCORECLICK_PROVIDER_ALIAS", "stub")
    settings = load_settings(env)
    services = open_services(settings)
    services.db.apply_bootstrap_migration()
    seed_default_memberships(services.db.engine)
    return create_app(services, serve_frontend=True)


def main() -> None:
    parser = argparse.ArgumentParser(description="Run ScoreClick full-stack API + Frontend server")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    app = build_runtime_app()
    uvicorn.run(app, host=args.host, port=args.port)


if __name__ == "__main__":
    main()
