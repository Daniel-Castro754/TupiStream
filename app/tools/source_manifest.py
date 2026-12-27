"""Assina e verifica o manifesto declarativo de fontes (Ed25519).

Uso:
    python -m app.tools.source_manifest generate-key --key-file manifest.key
    python -m app.tools.source_manifest sign --manifest sources.json --key-file manifest.key --out signed.json
    python -m app.tools.source_manifest verify --file signed.json --public-key <base64>

O arquivo gerado por `sign` é o envelope {"manifest": ..., "signature": ...}
que deve ser publicado em SOURCE_MANIFEST_URL. A chave privada nunca vai para o
repositório nem para o servidor; só a pública fica em
SOURCE_MANIFEST_PUBLIC_KEY.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from app.services import source_manifest as manifest


def _cmd_generate_key(args) -> int:
    private_b64, public_b64 = manifest.generate_keypair()
    key_file = Path(args.key_file)
    key_file.parent.mkdir(parents=True, exist_ok=True)
    key_file.write_text(private_b64 + "\n", encoding="ascii")
    try:
        key_file.chmod(0o600)
    except OSError:
        pass
    print(public_b64)
    return 0


def _cmd_sign(args) -> int:
    raw = json.loads(Path(args.manifest).read_text(encoding="utf-8"))
    manifest.parse_manifest_payload(raw)
    key = Path(args.key_file).read_text(encoding="ascii").strip()
    signature = manifest.sign_manifest(raw, key)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(
        json.dumps({"manifest": raw, "signature": signature}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(f"assinado: {out}")
    return 0


def _cmd_verify(args) -> int:
    raw, signature = manifest.read_document(Path(args.file))
    if not signature:
        print("sem assinatura")
        return 1
    if not manifest.verify_signature(raw, signature, args.public_key.strip()):
        print("assinatura inválida")
        return 1
    manifest.parse_manifest_payload(raw)
    print("ok")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Manifesto de fontes: chaves e assinatura.")
    sub = parser.add_subparsers(dest="cmd", required=True)

    gen = sub.add_parser("generate-key", help="Gera um par Ed25519; imprime a chave pública.")
    gen.add_argument("--key-file", required=True, help="Arquivo da chave privada (base64).")
    gen.set_defaults(func=_cmd_generate_key)

    sign = sub.add_parser("sign", help="Assina um manifesto JSON e grava o envelope.")
    sign.add_argument("--manifest", required=True)
    sign.add_argument("--key-file", required=True)
    sign.add_argument("--out", required=True)
    sign.set_defaults(func=_cmd_sign)

    verify = sub.add_parser("verify", help="Verifica a assinatura de um envelope.")
    verify.add_argument("--file", required=True)
    verify.add_argument("--public-key", required=True)
    verify.set_defaults(func=_cmd_verify)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
