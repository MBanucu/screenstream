#!/usr/bin/env python3
"""Write a CycloneDX SBOM for the files attached to a release.

The APK, AARs, wheel and sdist are the release. This records each one with its
SHA-256 and a purl, so a download can be matched to a component even without a
full transitive dependency graph. Maven Central and PyPI signatures remain the
authority for the libraries' own contents; this is the release-page inventory,
not a replacement for ``gpg --verify`` or ``gh attestation verify``.

    python3 tools/sbom.py <version> <output.json> <file> [<file> ...]
"""

import hashlib
import json
import sys
import uuid
from pathlib import Path

SCHEMA = "http://cyclonedx.org/schema/bom-1.5.schema.json"
NAMESPACE = "https://github.com/MBanucu/screenstream"


def component(path: Path, version: str) -> dict:
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    suffix = path.suffix.lower()
    if suffix in (".whl", ".gz") or path.name.endswith(".tar.gz"):
        purl = "pkg:pypi/screenstream-client@%s" % version
        kind = "library"
    elif suffix == ".apk":
        purl = "pkg:generic/screenstream-app@%s?download_url=%s" % (
            version, path.name)
        kind = "application"
    else:
        # AAR, sources/javadoc jars and POMs are all Maven components.
        purl = "pkg:maven/io.github.mbanucu/%s@%s" % (
            path.name.split("-%s" % version)[0].rsplit(".", 1)[0], version)
        kind = "library"
    return {
        "type": kind,
        "name": path.name,
        "version": version,
        "purl": purl,
        "hashes": [{"alg": "SHA-256", "content": digest}],
    }


def main() -> int:
    if len(sys.argv) < 4:
        print(__doc__.strip().splitlines()[-1], file=sys.stderr)
        return 2
    version, output = sys.argv[1], Path(sys.argv[2])
    files = [Path(name) for name in sys.argv[3:]]
    missing = [str(path) for path in files if not path.is_file()]
    if missing:
        print("missing: %s" % ", ".join(missing), file=sys.stderr)
        return 1
    payload = {
        "bomFormat": "CycloneDX",
        "specVersion": "1.5",
        "$schema": SCHEMA,
        "serialNumber": "urn:uuid:%s" % uuid.uuid5(
            uuid.NAMESPACE_URL, "%s/%s" % (NAMESPACE, version)),
        "version": 1,
        "metadata": {
            "component": {
                "type": "application",
                "name": "screenstream",
                "version": version,
            },
            "tools": [{"vendor": "screenstream", "name": "tools/sbom.py"}],
        },
        "components": [component(path, version) for path in files],
    }
    output.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n",
                      encoding="utf-8")
    print("wrote %s with %d components" % (output, len(payload["components"])))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
