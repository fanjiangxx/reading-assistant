"""Rehearse a cold restore with synthetic data. No real site, files or published ports."""
import json
import os
import re
import secrets
import subprocess
from contextlib import ExitStack, contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VOLUMES = ("database_key", "reader_identity", "book_identity", "mysql_data", "books", "notes")
IMAGE = "zhiye-reader:local"


def docker(*args, data=None, timeout=300):
    env = {k: v for k, v in os.environ.items() if not k.startswith(("COMPOSE_", "ZHIYE_", "DEEPSEEK_", "FINRAG_"))}
    env["COMPOSE_DISABLE_ENV_FILE"] = "1"
    if os.getenv("ZHIYE_BGE_DIR"):
        env["ZHIYE_BGE_DIR"] = os.environ["ZHIYE_BGE_DIR"]
    result = subprocess.run(["docker", *args], input=data, cwd=ROOT, env=env,
                            encoding="utf8", capture_output=True, timeout=timeout)
    if result.returncode:
        raise RuntimeError(f"Docker {args[0]} failed: {result.stderr[-900:]}")
    return result.stdout.strip()


def isolate(config, password):
    services = config["services"]
    if set(services) != {"api", "init", "worker", "mysql", "redis"}:
        raise ValueError("Review service list")
    if set(config["volumes"]) != {*VOLUMES, "redis_data", "channel"}:
        raise ValueError("Review volume list")
    for name, service in services.items():
        if service.get("container_name") or service.get("network_mode") or service.get("volumes_from"):
            raise ValueError("Unexpected shared resource")
        service.pop("ports", None)
        service.pop("build", None)
        service["restart"] = "no"
        service["pull_policy"] = "never"
        service["networks"] = {"default": None}
        for mount in service.get("volumes", []):
            if mount["type"] == "volume" and mount["source"] in config["volumes"]:
                continue
            if (name != "worker" or mount["type"] != "bind" or not mount.get("read_only")
                    or mount["target"] != "/models/bge-small-zh-v1.5"):
                raise ValueError("Unexpected host mount")
    config["networks"] = {"default": {"internal": True}}
    config["volumes"] = {name: {} for name in config["volumes"]}
    config.pop("name", None)
    api = services["api"]["environment"]
    for key in ("DEEPSEEK_API_KEY", "DEEPSEEK_BASE_URL", "FINRAG_MODEL"):
        api[key] = ""
    api["FINRAG_DEMO_PASSWORD"] = password
    return config


def require_drill_name(name):
    if not re.fullmatch("restoretest[0-9a-f]{20}", name):
        raise ValueError("Expected an isolated rehearsal project")


class Site:
    def __init__(self, password):
        self.name = "restoretest" + secrets.token_hex(10)
        config = json.loads(docker("compose", "-p", self.name, "-f", "compose.zhiye.yml", "config", "--format", "json"))
        self.config = json.dumps(isolate(config, password))

    def compose(self, *args):
        require_drill_name(self.name)
        return docker("compose", "-p", self.name, "-f", "-", *args, data=self.config)

    def start(self):
        self.compose("up", "-d", "--no-build", "--pull", "never", "--wait", "--wait-timeout", "210")

    def stop(self):
        self.compose("stop", "-t", "90")
        for service in ("api", "worker", "mysql", "redis"):
            cid = self.compose("ps", "-a", "-q", service)
            status = docker("inspect", "-f", "{{.State.Status}}:{{.State.ExitCode}}", cid)
            if status != "exited:0":
                raise RuntimeError(f"Unclean stop of {service}: {status}")

    def exercise(self, password, previous=None):
        fixture = (ROOT / "tests" / "restore_fixture.py").read_text("utf8")
        script = fixture + f"\nimport json\nprint(json.dumps(exercise({password!r}, {previous!r})))\n"
        output = docker("exec", "-i", self.compose("ps", "-q", "api"), "python", "-B", "-", data=script)
        result = json.loads(output.splitlines()[-1])
        if previous and previous != result:
            raise RuntimeError("Restored data differs from source")
        return result


@contextmanager
def temporary_site(password=""):
    site = Site(password)
    if docker("ps", "-aq", "--filter", f"label=com.docker.compose.project={site.name}") or docker(
        "volume", "ls", "-q", "--filter", f"name={site.name}_"
    ):
        raise RuntimeError("Rehearsal project is occupied")
    try:
        yield site
    finally:
        # Only ephemeral, freshly generated project names can ever reach cleanup.
        site.compose("down", "--volumes", "-t", "90")


def transfer(site, holder, digest=None):
    require_drill_name(site.name)
    if site.compose("ps", "-q"):
        raise RuntimeError("Cold copy requires stopped services")
    mounts = []
    for key in VOLUMES:
        name = site.name + "_" + key
        label = docker("volume", "inspect", "--format", '{{json .Labels}}', name)
        if json.loads(label).get("com.docker.compose.project") != site.name:
            raise RuntimeError("Unexpected volume owner")
        mode = "" if digest is not None else ",readonly"
        mounts.extend(["--mount", f"type=volume,src={name},dst=/state/{key}{mode}"])
    args = ["run", "--rm", "--network", "none", "--pull", "never", *mounts, "--volumes-from",
            holder + (":ro" if digest is not None else ":rw"), IMAGE, "sh", "-ec"]
    archive = "/snapshot/site.tar"
    if digest is None:
        command = f"tar --sparse --numeric-owner -cpf {archive} -C /state {' '.join(VOLUMES)}; sha256sum {archive}"
        return docker(*args, command).split()[0]
    if not re.fullmatch("[0-9a-f]{64}", digest):
        raise ValueError("Invalid digest")
    docker(*args, f"echo '{digest}  {archive}' | sha256sum -c - || {{ echo digest-mismatch >&2; exit 1; }}; "
                  'entry=$(find /state -mindepth 2 -print -quit); '
                  'test -z "$entry" || { echo occupied-target >&2; exit 1; }; '
                  f"tar --numeric-owner -xpf {archive} -C /state; "
                  f"tar --numeric-owner --compare -f {archive} -C /state")


def expect_refusal(target, holder, digest, reason):
    try:
        transfer(target, holder, digest)
    except RuntimeError as exc:
        if reason not in str(exc):
            raise
        print("Restore refused:", reason, flush=True)
        return
    raise RuntimeError(f"Expected restore to refuse {reason}")


def main():
    password = secrets.token_urlsafe(24)
    with ExitStack() as stack:
        source = stack.enter_context(temporary_site(password))
        target = stack.enter_context(temporary_site())
        print("Preparing isolated source", source.name, flush=True)
        source.start()
        baseline = source.exercise(password)
        print("Synthetic account, PDF, retrieval, citation, session and note verified", flush=True)
        source.stop()
        holder = docker("run", "-d", "--rm", "--network", "none", "--pull", "never",
                        "-v", "/snapshot", IMAGE, "sleep", "1200")
        stack.callback(docker, "stop", holder)
        digest = transfer(source, holder)
        print("Cold backup created on stopped source", flush=True)
        target.compose("create", "--no-build", "--pull", "never")
        expect_refusal(target, holder, "0" * 64, "digest-mismatch")
        transfer(target, holder, digest)
        expect_refusal(target, holder, digest, "occupied-target")
        print("Restored to new volumes", target.name, flush=True)
        target.start()
        target.exercise(password, baseline)
        print("Restored site matched", flush=True)
        target.stop()
        source.start()
        source.exercise(password, baseline)
        print("Original rehearsal site matched after rollback", flush=True)
    print("Rehearsal complete")


if __name__ == "__main__":
    main()
