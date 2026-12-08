"""End-to-end PostgreSQL Row Level Security (RLS) isolation verification script."""

from __future__ import annotations

import argparse
import sys
import uuid

import httpx


def _register_user(client: httpx.Client, email: str, password: str) -> dict:
    resp = client.post("/auth/register", json={"email": email, "password": password})
    assert resp.status_code == 201, f"Register failed ({resp.status_code}): {resp.text}"
    return resp.json()


def _create_note(client: httpx.Client, title: str, category: str, content: str) -> dict:
    resp = client.post(
        "/notes",
        json={"title": title, "category": category, "content": content},
    )
    assert resp.status_code == 201, f"Create note failed ({resp.status_code}): {resp.text}"
    return resp.json()


def run_rls_checks(base_url: str) -> None:
    run_id = uuid.uuid4().hex[:10]
    secret_a = f"SECRET_A_{run_id}"
    secret_b = f"SECRET_B_{run_id}"
    password = f"Pass!{run_id}Vault"

    with (
        httpx.Client(base_url=base_url, timeout=30.0) as client_a,
        httpx.Client(base_url=base_url, timeout=30.0) as client_b,
    ):
        user_a = _register_user(client_a, f"rls-a-{run_id}@example.com", password)
        user_b = _register_user(client_b, f"rls-b-{run_id}@example.com", password)
        print(f"Created Account A ({user_a['user']['id']}) and Account B ({user_b['user']['id']})")

        note_a = _create_note(
            client_a,
            title=f"Account A private incident {run_id}",
            category="Technical",
            content=f"Resolved queue saturation on billing shard using {secret_a} rate limiting.",
        )
        note_b = _create_note(
            client_b,
            title=f"Account B private project {run_id}",
            category="System Design",
            content=f"Designed cache invalidation pipeline around {secret_b} lease tokens.",
        )
        a_id = note_a["id"]
        b_id = note_b["id"]

        # 1. Verify A can read and update A's own note.
        a_list = client_a.get("/notes")
        assert a_list.status_code == 200, f"A GET /notes failed: {a_list.text}"
        a_ids = {item["id"] for item in a_list.json()}
        assert a_id in a_ids and b_id not in a_ids, f"Unexpected A list IDs: {a_ids}"

        a_get = client_a.get(f"/notes/{a_id}")
        assert a_get.status_code == 200, f"A GET /notes/{{id}} failed: {a_get.text}"

        updated_content = (
            f"Resolved queue saturation on billing shard using {secret_a} adaptive throttling."
        )
        a_put = client_a.put(
            f"/notes/{a_id}",
            json={
                "title": f"Account A updated incident {run_id}",
                "category": "Technical",
                "content": updated_content,
            },
        )
        assert a_put.status_code == 200, f"A PUT /notes/{{id}} failed: {a_put.text}"
        assert a_put.json()["content"] == updated_content

        # 2. Verify B sees 0 rows of A in list and gets 403/404 on direct read/update/delete.
        b_list = client_b.get("/notes")
        assert b_list.status_code == 200, f"B GET /notes failed: {b_list.text}"
        b_rows = b_list.json()
        assert all(row["id"] != a_id and secret_a not in row["content"] for row in b_rows), (
            "RLS leak: Account B listed Account A's note"
        )

        b_get_a = client_b.get(f"/notes/{a_id}")
        assert b_get_a.status_code in (403, 404), (
            f"RLS leak: Account B GET A's note returned {b_get_a.status_code}"
        )

        b_put_a = client_b.put(
            f"/notes/{a_id}",
            json={
                "title": "Tampered title",
                "category": "Other",
                "content": "Tampered content",
            },
        )
        assert b_put_a.status_code in (403, 404), (
            f"RLS leak: Account B PUT A's note returned {b_put_a.status_code}"
        )

        b_del_a = client_b.delete(f"/notes/{a_id}")
        assert b_del_a.status_code in (403, 404), (
            f"RLS leak: Account B DELETE A's note returned {b_del_a.status_code}"
        )

        # 3. Verify B's pgvector search via /prep-answer returns 0 sources belonging to A.
        b_prep = client_b.post(
            "/prep-answer",
            json={"query": f"Tell me about {secret_a} billing shard rate limiting", "top_k": 5},
        )
        assert b_prep.status_code == 200, f"B POST /prep-answer failed: {b_prep.text}"
        b_sources = b_prep.json().get("sources", [])
        assert all(src["id"] != a_id and secret_a not in src["content"] for src in b_sources), (
            f"RLS leak in vector search: Account B retrieved A's note: {b_sources}"
        )

        # 4. Re-verify A's note remained intact and clean up both notes.
        a_verify = client_a.get(f"/notes/{a_id}")
        assert a_verify.status_code == 200 and a_verify.json()["content"] == updated_content, (
            "Account A's note was altered or missing after cross-tenant attempts"
        )

        assert client_a.delete(f"/notes/{a_id}").status_code == 200
        assert client_b.delete(f"/notes/{b_id}").status_code == 200

    print("PASS: PostgreSQL RLS enforced complete isolation between Account A and Account B.")


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify InterPrep Vault RLS isolation.")
    parser.add_argument(
        "--base-url",
        default="http://localhost:8000",
        help="Running InterPrep Vault base URL (default: http://localhost:8000)",
    )
    args = parser.parse_args()
    try:
        run_rls_checks(args.base_url.rstrip("/"))
    except AssertionError as exc:
        print(f"FAIL: {exc}", file=sys.stderr)
        return 1
    except httpx.HTTPError as exc:
        print(f"ERROR: HTTP request failed: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
