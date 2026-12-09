"""Local checks of the rendered internal-agent manifest.

Checks what the Agent Manager API would refuse, and that the files the manifest points at exist in this checkout.
Usage: check_manifest.py MANIFEST REPO_ROOT. Exits 1 on any failure.
"""
import os
import re
import sys

import yaml

PATH_RE = r"^/[A-Za-z0-9._\-/]*$"


def check(manifest: dict, root: str) -> list[str]:
    errs: list[str] = []

    def need(condition, message):
        if not condition:
            errs.append(message)

    spec = manifest["spec"]
    repo = spec["provisioning"]["repository"]
    build = spec["build"]
    iface = spec["inputInterface"]
    env = {e["key"]: e for e in spec["configurations"]["env"]}

    need(manifest.get("apiVersion") == "agent-manager.wso2.com/v1alpha1" and manifest.get("kind") == "Agent",
         "apiVersion/kind")
    need(re.fullmatch(r"[a-z0-9]([a-z0-9-]*[a-z0-9])?", spec["name"]) and len(spec["name"]) <= 25,
         "name must be a DNS label of at most 25 characters")
    need(spec["provisioning"]["type"] == "internal", "provisioning.type must be internal")
    need(repo["url"].startswith("https://github.com/"), "repository must be on github.com")
    need(re.fullmatch(PATH_RE, repo["appPath"]), "appPath pattern")
    need(build["type"] == "docker" and re.fullmatch(PATH_RE, build["docker"]["dockerfilePath"]),
         "docker build needs dockerfilePath")
    dockerfile = root + build["docker"]["dockerfilePath"]
    need(os.path.isfile(dockerfile), "dockerfilePath is not in this checkout: " + build["docker"]["dockerfilePath"])
    if os.path.isfile(dockerfile):
        with open(dockerfile) as fh:
            users = [ln.split(None, 1)[1].strip() for ln in fh if ln.startswith("USER ")]
        need(users and users[-1] not in ("root", "0"),
             "the Dockerfile must end as a non-root USER: the platform refuses an image that runs as root")
    need(spec["agentType"]["subType"] != "custom-api" or all(k in iface for k in ("port", "basePath", "schema")),
         "custom-api needs port, basePath and schema.path")
    need(os.path.isfile(root + iface["schema"]["path"]), "OpenAPI schema is not in this checkout: " + iface["schema"]["path"])
    need(env["CARE_ROLE"]["value"] == "all", "CARE_ROLE must be all: the platform runs one container")
    for key in ("HEALTHCLAW_MINT_SECRET", "SECRET_KEY"):
        need(env[key].get("isSensitive") is True and env[key]["value"], key + " must be sensitive and set")
    names = {v["name"] for mc in spec["modelConfig"] for v in mc["environmentVariables"]}
    need(names == {"ANTHROPIC_BASE_URL", "ANTHROPIC_API_KEY"},
         "modelConfig must map url and apikey to the Anthropic SDK variables")
    need(spec["configurations"].get("enableAutoInstrumentation") is True, "auto-instrumentation must be on")
    return errs


if __name__ == "__main__":
    with open(sys.argv[1]) as handle:
        problems = check(yaml.safe_load(handle), sys.argv[2])
    for problem in problems:
        print("    FAIL", problem)
    sys.exit(1 if problems else 0)
