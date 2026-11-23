"""mekhenet - simple HTTP API to pass command from services to host via socket

curl --unix-socket /run/offspot/mekhenet.sock http://host/service-is-enabled/ssh
"""

import contextlib
import re
import string
import subprocess
import tempfile
from pathlib import Path
from typing import Annotated, Any

import yaml
from fastapi import FastAPI
from fastapi import Path as FastAPIPath

try:
    from yaml import CDumper as Dumper
    from yaml import CSafeLoader as SafeLoader
except ImportError:
    # we don't NEED cython ext but it's faster so use it if avail.
    from yaml import Dumper, SafeLoader

docker_compose_path = Path("/etc/docker/compose.yml")
bootorder_re = re.compile(
    r"^BOOT_ORDER\s*=\s*(?P<value>0X[0-9A-Fa-f]+)\s*$", re.IGNORECASE
)
allowed_toggle_actions = ("enable", "disable")
allowed_services = ("ssh",)
systemctl_path = Path("/usr/bin/systemctl")

app = FastAPI()


def yaml_dump(data: Any) -> str:
    """YAML textual representation of data"""
    return yaml.dump(data, Dumper=Dumper, explicit_start=True, sort_keys=False)


def yaml_load(*args, **kwargs) -> Any:
    return yaml.load(*args, **kwargs, Loader=SafeLoader)


def read_bootorder() -> str:
    ps = subprocess.run(
        ["/usr/bin/rpi-eeprom-config"], check=False, capture_output=True, text=True
    )
    ps.check_returncode()
    boot_order = ""
    for line in ps.stdout.splitlines():
        if bootorder_re.match(line.strip()):
            boot_order = line.strip()
    return boot_order


def get_eeprom_config(new_bootorder: str) -> str:
    ps = subprocess.run(
        ["/usr/bin/rpi-eeprom-config"], check=False, capture_output=True, text=True
    )
    ps.check_returncode()
    new_lines = []
    found = {"BOOT_ORDER": False}
    for line in ps.stdout.splitlines():
        if bootorder_re.match(line.strip()):
            if found["BOOT_ORDER"]:
                continue
            found["BOOT_ORDER"] = True
            new_lines.append(f"BOOT_ORDER={new_bootorder}")
        elif line:
            new_lines.append(line)
    if not found["BOOT_ORDER"]:
        new_lines.append(f"BOOT_ORDER={new_bootorder}")
    return "\n".join(new_lines)


def is_valid_admin_pwd(admin_pwd: str) -> bool:
    return len(admin_pwd) <= 31 and set(admin_pwd) <= set(
        string.ascii_uppercase + string.ascii_lowercase + string.digits + "-" + "_"
    )


def update_password_in_compose(adminpass: str):
    # read compose
    compose = yaml_load(docker_compose_path.read_text())
    if not compose.get("services"):
        return

    # update env in every service defining it
    for svcname, svc in compose["services"].items():
        passwd = svc.get("environment", {}).get("ADMIN_PASSWORD")
        if passwd is not None:
            compose["services"][svcname]["environment"]["ADMIN_PASSWORD"] = adminpass

    # save back compose
    docker_compose_path.write_text(yaml_dump(compose))


@app.get("/reboot/{after_seconds}")
async def request_host_reboot(
    after_seconds: Annotated[
        int, FastAPIPath(title="Nb. of seconds after which to reboot")
    ],
):
    reboot = subprocess.run(
        [
            str(systemctl_path),
            "reboot",
            "--when",
            f"+{after_seconds!s}s",
        ],
        check=False,
    )
    return {"success": reboot.returncode == 0}


@app.get("/toggle-service/{action}/{name}")
async def request_service_toggle(
    action: Annotated[str, FastAPIPath(title="Action to use (enable/disable)")],
    name: Annotated[str, FastAPIPath(title="Name of service to toggle")],
):
    if action not in allowed_toggle_actions:
        return {
            "success": False,
            "details": f"Forbidden action. Only {', '.join(allowed_toggle_actions)}",
        }
    if name not in allowed_services:
        return {
            "success": False,
            "details": "Forbidden service.",
        }
    toggle = subprocess.run(
        [str(systemctl_path), action, name],
        check=False,
    )
    return {"success": toggle.returncode == 0}


@app.get("/service-is-enabled/{name}")
async def request_service_enabled(
    name: Annotated[str, FastAPIPath(title="Name of service to query")],
):
    if name not in allowed_services:
        return {
            "success": False,
            "details": "Forbidden service.",
        }
    toggle = subprocess.run(
        [str(systemctl_path), "is-enabled", name],
        text=True,
        capture_output=True,
        check=False,
    )
    if toggle.stdout.strip() in ("enabled", "disabled"):
        return {"success": True, "enabled": toggle.stdout.strip() == "enabled"}

    return {"success": False, "details": toggle.stdout.splitlines()[0].strip()}


@app.get("/update-bootorder/{order}")
async def request_host_update_bootorder(
    order: Annotated[str, FastAPIPath(title="EEPROM Boot Order string")],
):
    if not bootorder_re.match(f"BOOT_ORDER={order}"):
        return {"success": False, "details": f"Incorrect boot-order value: {order}"}
    if (
        "RPI_EEPROM_IMMEDIATE_UPDATE=1"
        not in Path("/etc/default/rpi-eeprom-update").read_text().splitlines()
    ):
        return {
            "success": False,
            "details": "RPI_EEPROM_IMMEDIATE_UPDATE not configured",
        }
    config = get_eeprom_config(order)
    log = ""
    log += config
    log += "\n"
    with tempfile.NamedTemporaryFile(
        prefix="epprom_config_", suffix=".txt", delete=True
    ) as fh:
        config_path = Path(fh.name)
        log += f"{config=}\n{config_path=}"
        config_path.write_text(config)
        update = subprocess.run(
            ["/usr/bin/rpi-eeprom-config", "--apply", str(config_path)],
            check=False,
            capture_output=True,
            text=True,
        )
    return {
        "success": update.returncode == 0,
        "details": f"Apply exit-code {update.returncode}"
        if update.returncode != 0
        else None,
    }


@app.get("/get-bootorder/")
async def request_bootorder():
    boot_order = ""
    with contextlib.suppress(Exception):
        boot_order = read_bootorder()
    if not boot_order:
        return {
            "success": False,
            "details": "Unable to read boot-order from firmware",
        }
    return {"success": True, "value": boot_order}


@app.get("/update-adminpass/{adminpass}")
async def request_adminpass_update(
    adminpass: Annotated[str, FastAPIPath(title="New admin password")],
):
    if not is_valid_admin_pwd(adminpass):
        return {
            "success": False,
            "details": "Invalid password",
        }
    try:
        update_password_in_compose(adminpass=adminpass)
    except Exception:
        return {
            "success": False,
            "details": "Failed to update compose",
        }

    return {"success": True}
