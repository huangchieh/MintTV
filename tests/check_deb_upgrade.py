"""Exercise MintTV install, upgrade and reinstall in a disposable dpkg root.

Requires fakeroot on the development machine. No sudo, downloads or changes to
the host package database. Only run with trusted MintTV builds from this repo.
"""

import argparse
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory


def output(*args, **kwargs):
    return subprocess.check_output(args, text=True, **kwargs).strip()


def seed_dependencies(admin, packages):
    # Check only this package's direct dependency versions. The host supplies
    # the libraries when the test runs the packaged launcher.
    names = set()
    for package in packages:
        assert output("dpkg-deb", "-f", package, "Package") == "minttv"
        for dep in output("dpkg-deb", "-f", package, "Depends").split(","):
            names.add(dep.split()[0])
    for directory in ("info", "triggers", "updates"):
        (admin / directory).mkdir(parents=True)
    fmt = r"${Package} ${Architecture} ${Version} ${db:Status-Status}\n"
    records = output("dpkg-query", "-W", "-f=" + fmt, *sorted(names))
    arch = output("dpkg", "--print-architecture")
    with (admin / "status").open("w") as fp:
        for line in records.splitlines():
            name, platform, version, status = line.split()
            if platform not in (arch, "all") or status != "installed":
                continue
            fp.write(f"Package: {name}\nStatus: install ok installed\nArchitecture: {platform}\n"
                     f"Version: {version}\nDescription: host dependency\n"
                     "Maintainer: MintTV <minttv@localhost>\n\n")
            (admin / "info" / f"{name}.list").touch()


def check(work, packages):
    root = work / "root"
    admin = root / "var/lib/dpkg"
    seed_dependencies(admin, packages)
    home = work / "home"
    home.mkdir()
    env = dict(HOME=str(home), PATH="/usr/sbin:/usr/bin:/sbin:/bin", LANG="C.UTF-8")
    launcher = root / "usr/bin/minttv"
    config = home / ".config/minttv"
    snapshot = None
    for package in packages:
        version = output("dpkg-deb", "-f", package, "Version")
        subprocess.run(["fakeroot", "dpkg", f"--root={root}", f"--admindir={admin}",
                        f"--log={work / 'dpkg.log'}", "--no-triggers", "--install", package],
                       cwd=work, env=env, check=True)
        assert output("dpkg-query", f"--admindir={admin}", "-W", "-f=${Version}", "minttv") == version
        assert output(launcher, "--version", env=env) == f"MintTV {version}"
        output(launcher, "--init-config", env=env)
        if snapshot is None:
            prefs = config / "settings.json"
            prefs.write_text(json.dumps(dict(json.loads(prefs.read_text()), volume=37,
                                             last_channel=33, muted=True)))
            keys = config / "keybindings.json"
            keys.write_text(json.dumps(dict(json.loads(keys.read_text()), K="show_info")))
            channels = config / "channels.json"
            lineup = json.loads(channels.read_text())
            lineup["channels"][0]["name"] = "自定义台名"
            channels.write_text(json.dumps(lineup))
            snapshot = {p: p.read_bytes() for p in (prefs, keys, channels)}
        listed = output(launcher, "--list-channels", env=env)
        assert "自定义台名" in listed and "四川卫视" in listed and "成都少儿" in listed
        older = version == "0.1.0"
        prior_lineup = version in ("0.1.0", "0.1.1", "0.1.2", "0.1.3")
        has_chongqing = prior_lineup or version in ("0.1.4", "0.1.5")
        count = 57 if older else 42 if prior_lineup else 40 if has_chongqing else 39
        assert ("重庆卫视" in listed) == has_chongqing
        assert f"共 {count} 个频道" in listed and "吉林影视" in listed
        for station in ("成都都市生活", "吉林乡村"):
            assert (station in listed) == prior_lineup, station
        for station in ("康巴卫视", "广安新闻综合", "广安公共频道", "营山电视台", "泸县新闻综合",
                        "沐川综合频道", "甘孜综合频道", "黑水新闻综合", "金川新闻综合", "金川乡村频道",
                        "松潘新闻综合", "楚雄新闻", "西藏藏语卫视", "吉林都市", "吉林生活"):
            assert (station in listed) == older, station
        assert all(p.read_bytes() == data for p, data in snapshot.items())
        print(f"MintTV {version} launched with profile intact", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("package", type=Path)
    parser.add_argument("--previous", type=Path)
    args = parser.parse_args()
    new = args.package.resolve()
    with TemporaryDirectory(prefix="minttv-install-") as tmp:
        check(Path(tmp), [new, new])
    if args.previous:
        with TemporaryDirectory(prefix="minttv-upgrade-") as tmp:
            check(Path(tmp), [args.previous.resolve(), new, new])
