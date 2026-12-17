{
  runCommand,
  python3,
  git,
  mu,
  cacert,
}:
let
  py = python3.withPackages (ps: [
    ps.mcp
    ps.uvicorn
    ps.starlette
    ps.httpx
  ]);
  a = ./agent;
in
runCommand "oracle-agent-tests"
  {
    nativeBuildInputs = [
      py
      git
    ];
  }
  ''
    export HOME=$TMPDIR SSL_CERT_FILE=${cacert}/etc/ssl/certs/ca-bundle.crt
    cd $TMPDIR
    python3 -I -u ${a}/test_agent_tools.py ${a}/agent_tools.py
    python3 -I -u ${a}/test_agent_mail.py ${a}/agent_tools.py ${mu}/bin/mu ${a}/oracle_mail.py
    python3 -I -u ${a}/test_oracle_agent.py ${a}/agent_tools.py ${a}/oracle_agent.py
    python3 -I -u ${a}/test_agent_push.py ${a}/agent_push.py ${a}/agent_tools.py
    python3 -I -u ${a}/test_agent_github.py ${a}/agent_tools.py
    python3 -I -u ${a}/test_skills.py ${a}/agent_tools.py
    python3 -I -u ${a}/test_subagents.py ${a}/agent_tools.py ${a}/oracle_agent.py
    python3 -I -u ${a}/test_sandbox.py ${a}/oracle_sandbox.py
    python3 -I -u ${a}/test_chat.py ${a}/oracle_chat.py ${a}/oracle_agent.py ${a}/agent_tools.py
    python3 -I -u ${a}/test_remote_chat.py ${a}/oracle_remote_chat.py
    touch $out
  ''
