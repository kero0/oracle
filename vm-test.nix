{ pkgs, module }:
pkgs.testers.runNixOSTest {
  name = "oracle-sandbox";
  nodes.oracle = {
    imports = [ module ];
    virtualisation.memorySize = 3072;
    environment.systemPackages = [
      pkgs.socat
      pkgs.jq
      pkgs.curl
    ];
    users.users.me = {
      isNormalUser = true;
      extraGroups = [ "wheel" ];
    };
    services.oracle = {
      enable = true;
      user = "me";
      interface = "eth1";
      address = "192.168.1.1";
      lan = "192.168.1.0/24";
      llama = {
        gpu = false;
        models = { };
        auxModels = { };
      };
      weather = {
        latitude = "0";
        longitude = "0";
      };
      github.enable = true;
      chat = {
        enable = true;
        homeserver = "http://192.168.1.2:6167";
        homeserverAddress = "192.168.1.2";
        allowedUsers = [ "@me:x" ];
      };
    };
  };

  testScript = ''
    import json

    oracle.wait_for_unit("multi-user.target")
    oracle.wait_for_unit("oracle-sandbox.socket")
    oracle.wait_for_unit("agent-tools.service")
    # a new host makes its own llama key
    oracle.succeed("test -s /etc/secrets/llama-api-key && stat -c %a /etc/secrets/llama-api-key | grep -x 600")

    # a workspace the way agent-net makes them
    oracle.succeed(
        "install -d -o agent-net -g agent-net -m 0770 /srv/repos/workspaces/fix-x",
        "su -s /bin/sh agent-net -c 'cd /srv/repos/workspaces/fix-x && umask 0007 && ${pkgs.git}/bin/git init -q && echo hi > a.txt'",
    )
    oracle.succeed("install -o agent-net -g agent-net -m 0660 ${pkgs.writeText "get.py" ''
      import urllib.request
      print(urllib.request.urlopen("http://127.0.0.1:8999/a.txt").read())
    ''} /srv/repos/workspaces/fix-x/get.py")

    def run(cmd, timeout=60, user="agent-net"):
        req = json.dumps({"workspace": "fix-x", "command": cmd, "timeout": timeout})
        out = oracle.succeed(f"echo '{req}' | su -s /bin/sh {user} -c 'socat -t 120 - UNIX-CONNECT:/run/oracle-sandbox.sock'")
        print(cmd, "->", out)
        return json.loads(out)

    r = run("id -un; id -gn; pwd; cat a.txt")
    assert r["exit"] == 0, r
    assert r["output"].split() == ["oracle-sandbox", "agent-net", "/srv/work", "hi"], r

    r = run("echo made > new.txt && ls -l new.txt")
    assert r["exit"] == 0, r
    oracle.succeed("su -s /bin/sh agent-net -c 'grep made /srv/repos/workspaces/fix-x/new.txt && echo more >> /srv/repos/workspaces/fix-x/new.txt'")

    r = run("git status --short; touch .git/config")
    assert r["exit"] != 0 and "Read-only file system" in r["output"] and "a.txt" in r["output"] and "dubious" not in r["output"], r

    r = run("ls -A /run /srv /var; ls /var/lib/agent-net /run/agent-push.sock /run/oracle-sandbox.sock /etc/credstore 2>&1 | head; true")
    assert "agent-push.sock" not in r["output"].split("\n")[0] and "No such file" in r["output"], r
    assert "repos" not in r["output"].split(), r

    # the host's 8020 isn't there: its lo is its own
    r = run("(exec 3<>/dev/tcp/192.168.1.2/80) 2>&1; (exec 3<>/dev/tcp/127.0.0.1/8020) 2>&1; ls /sys/class/net", timeout=30)
    assert not r["timed_out"] and r["output"].split()[-1] == "lo" and "unreachable" in r["output"] and "refused" in r["output"], r
    r = run("python3 -m http.server 8999 --bind 127.0.0.1 & sleep 5; python3 get.py; kill %1", timeout=60)
    assert "b'hi" in r["output"], r

    r = run("ps -e | wc -l")
    assert int(r["output"].strip()) < 10, r

    r = run("sleep 30", timeout=10)
    assert r["timed_out"] and r["exit"] != 0, r

    # only agent-net (and me, I am in its group) may ask
    oracle.fail("echo '{}' | su -s /bin/sh nobody -c 'socat - UNIX-CONNECT:/run/oracle-sandbox.sock'")

    # loopback: the chat bot reaches the tool servers, the sandbox user doesn't
    # (with the groups their units have)
    def reach(user, url, groups=""):
        extra = f"-p SupplementaryGroups={groups}" if groups else ""
        code = oracle.succeed(f"systemd-run --quiet --pipe --wait --collect -p User={user} {extra} ${pkgs.curl}/bin/curl -s -m 3 -o /dev/null -w '%{{http_code}}' {url} || true").strip()
        print(user, url, code)
        return code not in ("", "000")

    assert reach("oracle-chat", "http://127.0.0.1:8020/mcp", "agent-clients")
    assert reach("oracle-chat", "http://127.0.0.1:18021/mcp", "agent-clients")
    assert not reach("oracle-chat", "http://127.0.0.1:8888/healthz", "agent-clients")
    assert not reach("oracle-sandbox", "http://127.0.0.1:8020/mcp")
    assert not reach("oracle-sandbox", "http://127.0.0.1:18021/mcp")
  '';
}
