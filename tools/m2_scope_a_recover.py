"""Finite Scope A image recovery. Default inert; never grants native admission.

Only an exact frozen recovery plan, verified partial installation and new local
root/foreground confirmation may create the exclusive recovery namespace. No
installation, reset, deletion, account change, login, agent or paid fallback.
"""
import argparse
from contextlib import contextmanager
import errno
import fcntl
import hashlib
import json
import os
from pathlib import Path,PurePosixPath
import re
import secrets
import select
import selectors
import signal
import socket
import stat
import struct
import subprocess
import sys
import threading
import time

sys.dont_write_bytecode=True
sys.pycache_prefix='/dev/null'
CONTRACT=json.loads(r'''{
  "schema": "loopn.scope-a-recovery-design-source.v1",
  "PR": 17,
  "commit": "faafc053edb16e9e925b1a70f17462edf6ef2a3d",
  "tree": "2a849b69dab41f138bfa24da385f2644a32e77d2",
  "plan_sha256": "d31e087f50cbdcfb7dee958fc8e3f0351cb317e3a2c7aaef5312e6c9d68f45db",
  "source_digest": "4004c8bbc231e6528dc32963c55e9b712f61d38c7dae342e9724282071548e3d",
  "source_archive_sha256": "5df859ec31f46c6031aa5007af078e86675c70bc105571840aff99c2bab6c867",
  "expected_actions": [
    "account_step_1",
    "account_step_2",
    "account_step_3",
    "account_step_4",
    "account_step_5",
    "account_step_6",
    "account_step_7",
    "account_step_8",
    "set_nonsecret_plan_directory_permissions",
    "mkdir:/var/lib/loopn-controller",
    "mkdir:/var/lib/loopn-controller/acceptance",
    "mkdir:/var/lib/loopn-controller/credentials",
    "mkdir:/var/lib/loopn-worker",
    "mkdir:/var/lib/loopn-worker/jobs",
    "mkdir:/var/lib/loopn-worker/runtime",
    "mkdir:/var/lib/loopn-worker/runtime/codex-resources",
    "mkdir:/var/lib/loopn-worker/auth",
    "mkdir:/var/lib/loopn-worker/relay",
    "mkdir:/var/lib/loopn-worker/ledger",
    "mkdir:/var/lib/loopn-worker/policy",
    "mkdir:/var/lib/loopn-worker/.loopn-policy",
    "mkdir:/var/lib/loopn-worker/.config",
    "mkdir:/var/lib/loopn-worker/.local",
    "mkdir:/var/lib/loopn-worker/.local/share",
    "mkdir:/var/lib/loopn-worker/.local/share/containers",
    "mkdir:/run/loopn-m2-worker",
    "mkdir:/run/loopn-m2-worker/private",
    "mkdir:/opt/loopn",
    "mkdir:/opt/loopn/bin",
    "mkdir:/opt/loopn/loopn",
    "mkdir:/opt/loopn/ops",
    "mkdir:/opt/loopn/policy",
    "mkdir:/opt/loopn/loopn/engineering",
    "mkdir:/opt/loopn/ops/reviewed",
    "mkdir:/opt/loopn/policy/acceptance",
    "mkdir:/opt/loopn/policy/runtime",
    "write:/opt/loopn/bin/loopn-m2-acceptance",
    "write:/opt/loopn/bin/loopn-m2-bind",
    "write:/opt/loopn/bin/loopn-m2-stage-runtime",
    "write:/opt/loopn/bin/loopn-m2-supervise",
    "write:/opt/loopn/bin/loopn-worker",
    "write:/opt/loopn/loopn/__init__.py",
    "write:/opt/loopn/loopn/engineering/__init__.py",
    "write:/opt/loopn/loopn/engineering/acceptance.py",
    "write:/opt/loopn/loopn/engineering/agent.py",
    "write:/opt/loopn/loopn/engineering/agent_controller.py",
    "write:/opt/loopn/loopn/engineering/agent_process.py",
    "write:/opt/loopn/loopn/engineering/agent_rpc.py",
    "write:/opt/loopn/loopn/engineering/agent_store.py",
    "write:/opt/loopn/loopn/engineering/cgroups.py",
    "write:/opt/loopn/loopn/engineering/checkout.py",
    "write:/opt/loopn/loopn/engineering/ci.py",
    "write:/opt/loopn/loopn/engineering/client_boundary.py",
    "write:/opt/loopn/loopn/engineering/client_init.py",
    "write:/opt/loopn/loopn/engineering/code_mode_init.py",
    "write:/opt/loopn/loopn/engineering/codex.py",
    "write:/opt/loopn/loopn/engineering/collector.py",
    "write:/opt/loopn/loopn/engineering/contracts.py",
    "write:/opt/loopn/loopn/engineering/credential.py",
    "write:/opt/loopn/loopn/engineering/github.py",
    "write:/opt/loopn/loopn/engineering/gitstore.py",
    "write:/opt/loopn/loopn/engineering/handoff.py",
    "write:/opt/loopn/loopn/engineering/history.py",
    "write:/opt/loopn/loopn/engineering/install_runtime.py",
    "write:/opt/loopn/loopn/engineering/installation.py",
    "write:/opt/loopn/loopn/engineering/jobs.py",
    "write:/opt/loopn/loopn/engineering/journal.py",
    "write:/opt/loopn/loopn/engineering/kernel_observation.py",
    "write:/opt/loopn/loopn/engineering/model_artifacts.py",
    "write:/opt/loopn/loopn/engineering/native_acceptance.py",
    "write:/opt/loopn/loopn/engineering/native_policy.py",
    "write:/opt/loopn/loopn/engineering/pipeline.py",
    "write:/opt/loopn/loopn/engineering/podman.py",
    "write:/opt/loopn/loopn/engineering/prepare_acceptance.py",
    "write:/opt/loopn/loopn/engineering/profile.py",
    "write:/opt/loopn/loopn/engineering/publication.py",
    "write:/opt/loopn/loopn/engineering/relay.py",
    "write:/opt/loopn/loopn/engineering/relay_entry.py",
    "write:/opt/loopn/loopn/engineering/relay_io.py",
    "write:/opt/loopn/loopn/engineering/relay_runtime.py",
    "write:/opt/loopn/loopn/engineering/runtime.py",
    "write:/opt/loopn/loopn/engineering/source.py",
    "write:/opt/loopn/loopn/engineering/supervision.py",
    "write:/opt/loopn/loopn/engineering/supervisor.py",
    "write:/opt/loopn/loopn/engineering/verification.py",
    "write:/opt/loopn/loopn/engineering/verifier.py",
    "write:/opt/loopn/loopn/engineering/worker.py",
    "write:/opt/loopn/loopn/engineering/worker_daemon.py",
    "write:/opt/loopn/loopn/engineering/worker_process.py",
    "write:/opt/loopn/loopn/engineering/workspace.py",
    "write:/opt/loopn/loopn/store.py",
    "write:/opt/loopn/m2-release.json",
    "write:/opt/loopn/ops/loopn-worker.service.in",
    "write:/opt/loopn/ops/loopn-worker.socket.in",
    "write:/opt/loopn/ops/reviewed/loopn-m2-worker.service",
    "write:/opt/loopn/ops/reviewed/loopn-m2-worker.socket",
    "write:/opt/loopn/ops/reviewed/loopn-verify.yml",
    "write:/opt/loopn/policy/acceptance/m2.pins.json",
    "write:/opt/loopn/policy/runtime/codex-0.163.0-linux-x86_64.pins.json",
    "write:/etc/systemd/system/loopn-m2-worker.service",
    "write:/etc/systemd/system/loopn-m2-worker.socket",
    "daemon_reload",
    "stage_exact_existing_runtime",
    "stage_pinned_image_in_bounded_temporary_unit"
  ],
  "expected_receipted_files_before_image_return": 68,
  "expected_unreceipted_generated_stage_files": 4,
  "trace_files_sha256": {
    "tools/m2_scope_a_setup.py": "feaf24e11bdb2c06de0a95df6067b51346260a8cbc4998d66247bfa7510cefa0",
    "bin/loopn-m2-bind": "42df73a3aacf3df92d38a6c9ea563a383e5ba7e6142489547f0c475e60266cb9",
    "loopn/engineering/prepare_acceptance.py": "8f250291e104ca9c08d986607d2d010aa70fe00df7fccccb6887713e0308b581",
    "loopn/engineering/installation.py": "c6c1a2b3b7e4b78fa4fb6ad7419128527a15ffb36aa7adeaf05b02b1c4a3fbd3",
    "loopn/engineering/worker_process.py": "8e8f1c0246c7d1993579d2785389d1f8c547328ae39be62a835776f4163f0a31",
    "loopn/engineering/supervisor.py": "189f4595f4b721280cea4793af94317b56e0773559b7ee4f4f53ecffea1c7d6d",
    "policy/acceptance/m2.pins.json": "65b898c57e64fc2426ac394f4f77295307b4c7698e74121158e72116c52fac51",
    "policy/runtime/codex-0.163.0-linux-x86_64.pins.json": "8710e85371954bf5cb802b8ce0b9b77d0e9cc9e4ea94b79ae98cfe83abf131bd"
  },
  "receipt_file_catalogue": {
    "/opt/loopn/bin/loopn-m2-acceptance": {
      "sha256": "7eaf2252ebdee301ec216a157c179bbb17578996c0af608fad76bbba5923b302",
      "size": 1409,
      "uid": 0,
      "gid": 0,
      "mode": 420
    },
    "/opt/loopn/bin/loopn-m2-bind": {
      "sha256": "42df73a3aacf3df92d38a6c9ea563a383e5ba7e6142489547f0c475e60266cb9",
      "size": 1410,
      "uid": 0,
      "gid": 0,
      "mode": 420
    },
    "/opt/loopn/bin/loopn-m2-stage-runtime": {
      "sha256": "16659fe322ffbf0d6b0b2744ec81ad49bccc4039eebefcf945f770b7a4e0514b",
      "size": 1407,
      "uid": 0,
      "gid": 0,
      "mode": 420
    },
    "/opt/loopn/bin/loopn-m2-supervise": {
      "sha256": "c485592d042c77ec826b706a945642d86b0d8ba9cecb3920e2f004d55738606b",
      "size": 1402,
      "uid": 0,
      "gid": 0,
      "mode": 420
    },
    "/opt/loopn/bin/loopn-worker": {
      "sha256": "74f99d235bc63af6639893fb844691b77547b8d539ee5d52e4cd669b8331d2a7",
      "size": 1405,
      "uid": 0,
      "gid": 0,
      "mode": 420
    },
    "/opt/loopn/loopn/__init__.py": {
      "sha256": "a3ddcfa61d6785823e60fad3858204d6c58adb801b3ba798553a7c452bd608ef",
      "size": 200,
      "uid": 0,
      "gid": 0,
      "mode": 420
    },
    "/opt/loopn/loopn/engineering/__init__.py": {
      "sha256": "388259fcc7b4bbaa52f8c099efd0b16b3610ad458153f4cbdc55ccf7d9e4894d",
      "size": 226,
      "uid": 0,
      "gid": 0,
      "mode": 420
    },
    "/opt/loopn/loopn/engineering/acceptance.py": {
      "sha256": "39211af8677ab2a5fbbda390eef343bc711656f4c342e31787c4ec69accf7fde",
      "size": 15354,
      "uid": 0,
      "gid": 0,
      "mode": 420
    },
    "/opt/loopn/loopn/engineering/agent.py": {
      "sha256": "53ef96d52075d2c3c01ebad82a1d709ca1c7da9685922fadca5cb859a906a152",
      "size": 17878,
      "uid": 0,
      "gid": 0,
      "mode": 420
    },
    "/opt/loopn/loopn/engineering/agent_controller.py": {
      "sha256": "3c4ceb34bae14d3a040bc1f22617b493bcc528b17798f805a3b286a89b36b915",
      "size": 10554,
      "uid": 0,
      "gid": 0,
      "mode": 420
    },
    "/opt/loopn/loopn/engineering/agent_process.py": {
      "sha256": "ef021ac9bbef2777efc0cdf0174b220f7644327cd3e4149e0def27e31aa545df",
      "size": 19954,
      "uid": 0,
      "gid": 0,
      "mode": 420
    },
    "/opt/loopn/loopn/engineering/agent_rpc.py": {
      "sha256": "6a2bf29511398a6d496ea5b622a901e0878551e6a286c11aea1ad859fc9e5dd5",
      "size": 8632,
      "uid": 0,
      "gid": 0,
      "mode": 420
    },
    "/opt/loopn/loopn/engineering/agent_store.py": {
      "sha256": "05d06f54da853c3b0fda714fb71896e10c37e1980535a52e73692392fe1a1aae",
      "size": 7367,
      "uid": 0,
      "gid": 0,
      "mode": 420
    },
    "/opt/loopn/loopn/engineering/cgroups.py": {
      "sha256": "d550481466cfd57b4b99ff2d86364f1f460f3c412522d48eb9fdbbafd1d463b4",
      "size": 17775,
      "uid": 0,
      "gid": 0,
      "mode": 420
    },
    "/opt/loopn/loopn/engineering/checkout.py": {
      "sha256": "c916b3e4633bc1457a517648a8eddc3ef588f7caf10f0d26e398cfbee62a1ce6",
      "size": 9321,
      "uid": 0,
      "gid": 0,
      "mode": 420
    },
    "/opt/loopn/loopn/engineering/ci.py": {
      "sha256": "62f13e5c78c54dc9bddd02b02c99eb0ad9570ae501e2d6c6691340f5469dc53a",
      "size": 8511,
      "uid": 0,
      "gid": 0,
      "mode": 420
    },
    "/opt/loopn/loopn/engineering/client_boundary.py": {
      "sha256": "2315c502e669098d964fc2e38e788588f89d1e0b7c438c17a941dfed8c5a8a5e",
      "size": 8801,
      "uid": 0,
      "gid": 0,
      "mode": 420
    },
    "/opt/loopn/loopn/engineering/client_init.py": {
      "sha256": "fbf64ecdd2c28ec256a42f6f31789ccb58c02f1e7e8f2c4ec41fde52fcf7f63e",
      "size": 10709,
      "uid": 0,
      "gid": 0,
      "mode": 420
    },
    "/opt/loopn/loopn/engineering/code_mode_init.py": {
      "sha256": "5a218e19bdd1fc97e50ce648fd8b543e8aa6615626557f5e1c6c815e9d32c61f",
      "size": 8998,
      "uid": 0,
      "gid": 0,
      "mode": 420
    },
    "/opt/loopn/loopn/engineering/codex.py": {
      "sha256": "6bc110dc6ea6bb7ac925016245e258877b6f65ba0c04af30d69e9a7fac03aa93",
      "size": 8387,
      "uid": 0,
      "gid": 0,
      "mode": 420
    },
    "/opt/loopn/loopn/engineering/collector.py": {
      "sha256": "8723050dabd309263d8edfc7a89a2af4578d1adf40828635b413c79eeb2642b9",
      "size": 13513,
      "uid": 0,
      "gid": 0,
      "mode": 420
    },
    "/opt/loopn/loopn/engineering/contracts.py": {
      "sha256": "52ea31b0da940edbaac3b33e67232599a6b0ff8a11f59bda2e4ddb4c24b09b16",
      "size": 3636,
      "uid": 0,
      "gid": 0,
      "mode": 420
    },
    "/opt/loopn/loopn/engineering/credential.py": {
      "sha256": "692c88f03dbfda0b796776d1bae6a6b205e40699ca451aa87198da15e6dc60d5",
      "size": 1658,
      "uid": 0,
      "gid": 0,
      "mode": 420
    },
    "/opt/loopn/loopn/engineering/github.py": {
      "sha256": "e478a9fd1988db551f8b2a1b764b3b313e205960beda06614d0af468082081b9",
      "size": 16532,
      "uid": 0,
      "gid": 0,
      "mode": 420
    },
    "/opt/loopn/loopn/engineering/gitstore.py": {
      "sha256": "77959a61f3d2da53bd50940e62f0c5d8d8bc5d8eb665f429f93cf034cdde24d2",
      "size": 4126,
      "uid": 0,
      "gid": 0,
      "mode": 420
    },
    "/opt/loopn/loopn/engineering/handoff.py": {
      "sha256": "ee4e76bba96600e312a5e89b46ebd68ea2892062aea6a7e894eb45ed450e2de6",
      "size": 12190,
      "uid": 0,
      "gid": 0,
      "mode": 420
    },
    "/opt/loopn/loopn/engineering/history.py": {
      "sha256": "e2dd90ffa3edd61ad10d09951446d7a8740957e7f3860c45eb64e5dabded4a0d",
      "size": 5776,
      "uid": 0,
      "gid": 0,
      "mode": 420
    },
    "/opt/loopn/loopn/engineering/install_runtime.py": {
      "sha256": "967b10e3eacf413fcbc7b43e61d70d16d5fde67f77c73be113fd5198ae5e96fe",
      "size": 7365,
      "uid": 0,
      "gid": 0,
      "mode": 420
    },
    "/opt/loopn/loopn/engineering/installation.py": {
      "sha256": "c6c1a2b3b7e4b78fa4fb6ad7419128527a15ffb36aa7adeaf05b02b1c4a3fbd3",
      "size": 20857,
      "uid": 0,
      "gid": 0,
      "mode": 420
    },
    "/opt/loopn/loopn/engineering/jobs.py": {
      "sha256": "9c44cb9595e4b6d442ac7fe485d20b3deee2f949b422d27b6a377a79b80c2a6e",
      "size": 19762,
      "uid": 0,
      "gid": 0,
      "mode": 420
    },
    "/opt/loopn/loopn/engineering/journal.py": {
      "sha256": "bb976f3383062383e45363b9904bbafcd2ef903985b1df4529f7ac69c6bcc715",
      "size": 26882,
      "uid": 0,
      "gid": 0,
      "mode": 420
    },
    "/opt/loopn/loopn/engineering/kernel_observation.py": {
      "sha256": "0fcb4fcb8dd49394ddea2e40abf079f8778023b14111c3f88108ffdbb030f22f",
      "size": 11121,
      "uid": 0,
      "gid": 0,
      "mode": 420
    },
    "/opt/loopn/loopn/engineering/model_artifacts.py": {
      "sha256": "e9eda1e471bb1692d38f191c144106a4408c6fb8cc41d9399e58e776138c008a",
      "size": 3593,
      "uid": 0,
      "gid": 0,
      "mode": 420
    },
    "/opt/loopn/loopn/engineering/native_acceptance.py": {
      "sha256": "6415b42a7d050d5ebb175c9a255e56f3a9b71a0ab3fa9349fc46c2d097cf6081",
      "size": 14623,
      "uid": 0,
      "gid": 0,
      "mode": 420
    },
    "/opt/loopn/loopn/engineering/native_policy.py": {
      "sha256": "551e4e8d484bf98ffe32f207593112dbf146ab33915b5e6c64e192c4b0e3703a",
      "size": 8236,
      "uid": 0,
      "gid": 0,
      "mode": 420
    },
    "/opt/loopn/loopn/engineering/pipeline.py": {
      "sha256": "e8a7f16df235a14f91a50716b0bf5f30310bcab307504c3d497bd82c4e23fff8",
      "size": 5037,
      "uid": 0,
      "gid": 0,
      "mode": 420
    },
    "/opt/loopn/loopn/engineering/podman.py": {
      "sha256": "865c40339e8cab43c839831c08b46e0cbd06040d578e92cf66d2d5f3d4346882",
      "size": 13221,
      "uid": 0,
      "gid": 0,
      "mode": 420
    },
    "/opt/loopn/loopn/engineering/prepare_acceptance.py": {
      "sha256": "8f250291e104ca9c08d986607d2d010aa70fe00df7fccccb6887713e0308b581",
      "size": 20553,
      "uid": 0,
      "gid": 0,
      "mode": 420
    },
    "/opt/loopn/loopn/engineering/profile.py": {
      "sha256": "b5de86b1bc0770f298009df0a7d888782d9dac2a56801272ac04fbabe17c8bc1",
      "size": 6052,
      "uid": 0,
      "gid": 0,
      "mode": 420
    },
    "/opt/loopn/loopn/engineering/publication.py": {
      "sha256": "50f0611b1cbe33477a8d698750bda85e0cb925b46bc98ef155637d41206f8344",
      "size": 12257,
      "uid": 0,
      "gid": 0,
      "mode": 420
    },
    "/opt/loopn/loopn/engineering/relay.py": {
      "sha256": "105b92d9666f66c0072a3cd2a0b22d5da561693af21c1bcd0d38adc5aa6b6fb2",
      "size": 16078,
      "uid": 0,
      "gid": 0,
      "mode": 420
    },
    "/opt/loopn/loopn/engineering/relay_entry.py": {
      "sha256": "282eab91c5c6ff9b487860ab5e5a42292eb80950d0e59c0eb766eb194a01428c",
      "size": 3084,
      "uid": 0,
      "gid": 0,
      "mode": 420
    },
    "/opt/loopn/loopn/engineering/relay_io.py": {
      "sha256": "90be76560bda65374715a7c9acb970eca04eab42f4e505695cc49837ec056c28",
      "size": 3077,
      "uid": 0,
      "gid": 0,
      "mode": 420
    },
    "/opt/loopn/loopn/engineering/relay_runtime.py": {
      "sha256": "93462da2721e5ecce81441c7c8e2e84e8bd0a3ef219207995aaf7303211bbe7e",
      "size": 11538,
      "uid": 0,
      "gid": 0,
      "mode": 420
    },
    "/opt/loopn/loopn/engineering/runtime.py": {
      "sha256": "27f1459e10447989a86f04c68d144b84532ba88e7a3786de869ad6761149e772",
      "size": 15320,
      "uid": 0,
      "gid": 0,
      "mode": 420
    },
    "/opt/loopn/loopn/engineering/source.py": {
      "sha256": "ed018161be2364f09189444e95271de33188ae3f9caf5e10903626be7e57dd77",
      "size": 3966,
      "uid": 0,
      "gid": 0,
      "mode": 420
    },
    "/opt/loopn/loopn/engineering/supervision.py": {
      "sha256": "9a624c120d05c3ae264a737b07cafb746d85cd8d81b94623e97952d004816194",
      "size": 18610,
      "uid": 0,
      "gid": 0,
      "mode": 420
    },
    "/opt/loopn/loopn/engineering/supervisor.py": {
      "sha256": "189f4595f4b721280cea4793af94317b56e0773559b7ee4f4f53ecffea1c7d6d",
      "size": 21638,
      "uid": 0,
      "gid": 0,
      "mode": 420
    },
    "/opt/loopn/loopn/engineering/verification.py": {
      "sha256": "d4fac03af32b17f62b8ef91778c5cff9c12fae01f382fb637416d05faf4da1f3",
      "size": 2974,
      "uid": 0,
      "gid": 0,
      "mode": 420
    },
    "/opt/loopn/loopn/engineering/verifier.py": {
      "sha256": "454cb6de3d599e28b0a1742e345608e710be9d5c2ea124b4061392bf6ba9e8a6",
      "size": 10871,
      "uid": 0,
      "gid": 0,
      "mode": 420
    },
    "/opt/loopn/loopn/engineering/worker.py": {
      "sha256": "c281bc986ea7a22372ccbcd022e299afc02a5a014ea408e562d35b62e5fe5141",
      "size": 24761,
      "uid": 0,
      "gid": 0,
      "mode": 420
    },
    "/opt/loopn/loopn/engineering/worker_daemon.py": {
      "sha256": "570397c336df5abb6ad03ac16d6273048aaee892a4aff6fceee22471d211a56b",
      "size": 11796,
      "uid": 0,
      "gid": 0,
      "mode": 420
    },
    "/opt/loopn/loopn/engineering/worker_process.py": {
      "sha256": "8e8f1c0246c7d1993579d2785389d1f8c547328ae39be62a835776f4163f0a31",
      "size": 29460,
      "uid": 0,
      "gid": 0,
      "mode": 420
    },
    "/opt/loopn/loopn/engineering/workspace.py": {
      "sha256": "e532c8aa6d05a23c342d16344656cae58eceb198f152dd32a89c86603cfc5422",
      "size": 12204,
      "uid": 0,
      "gid": 0,
      "mode": 420
    },
    "/opt/loopn/loopn/store.py": {
      "sha256": "904070b622e8de94ce820ee19638a52d7bad6cb4ab81a246fdcce5178401d1b6",
      "size": 28669,
      "uid": 0,
      "gid": 0,
      "mode": 420
    },
    "/opt/loopn/m2-release.json": {
      "sha256": "b80b09e587c15e9cb28cd471c8d2c81a9f79d5d9b0b025ac7db0ade4b1e381d7",
      "size": 6624,
      "uid": 0,
      "gid": 0,
      "mode": 292
    },
    "/opt/loopn/ops/loopn-worker.service.in": {
      "sha256": "1c20dbbfa904bfe4cb2a9b2f74eddb8832a7526fb7f053e716cfe58d4690c928",
      "size": 946,
      "uid": 0,
      "gid": 0,
      "mode": 420
    },
    "/opt/loopn/ops/loopn-worker.socket.in": {
      "sha256": "ee9f6e83bc310331b1c90b06aabddf53034e8c3ea6b6dd28420d4f616e395108",
      "size": 556,
      "uid": 0,
      "gid": 0,
      "mode": 420
    },
    "/opt/loopn/ops/reviewed/loopn-m2-worker.service": {
      "sha256": "98f11162fd040c83199b55ec132ba27a18e47c35c89e423b64c952f06b263ced",
      "size": 992,
      "uid": 0,
      "gid": 0,
      "mode": 420
    },
    "/opt/loopn/ops/reviewed/loopn-m2-worker.socket": {
      "sha256": "ea522c0358fa5e71c954da1b8f1784847d9ff6baf70a52549a9e8886d4d2b46b",
      "size": 375,
      "uid": 0,
      "gid": 0,
      "mode": 420
    },
    "/opt/loopn/ops/reviewed/loopn-verify.yml": {
      "sha256": "c29ed7d46e572b12dda8179d8f0a4e1f2a45d04e1fedb7aa5afb7a251752bd89",
      "size": 2395,
      "uid": 0,
      "gid": 0,
      "mode": 420
    },
    "/opt/loopn/policy/acceptance/m2.pins.json": {
      "sha256": "65b898c57e64fc2426ac394f4f77295307b4c7698e74121158e72116c52fac51",
      "size": 3892,
      "uid": 0,
      "gid": 0,
      "mode": 420
    },
    "/opt/loopn/policy/runtime/codex-0.163.0-linux-x86_64.pins.json": {
      "sha256": "8710e85371954bf5cb802b8ce0b9b77d0e9cc9e4ea94b79ae98cfe83abf131bd",
      "size": 578,
      "uid": 0,
      "gid": 0,
      "mode": 420
    },
    "/etc/systemd/system/loopn-m2-worker.service": {
      "sha256": "98f11162fd040c83199b55ec132ba27a18e47c35c89e423b64c952f06b263ced",
      "size": 992,
      "uid": 0,
      "gid": 0,
      "mode": 420
    },
    "/etc/systemd/system/loopn-m2-worker.socket": {
      "sha256": "ea522c0358fa5e71c954da1b8f1784847d9ff6baf70a52549a9e8886d4d2b46b",
      "size": 375,
      "uid": 0,
      "gid": 0,
      "mode": 420
    },
    "/var/lib/loopn-worker/runtime/codex-resources/bwrap": {
      "sha256": "77360cb751ccedc5971391444ac86a8a33c15b04d6b4a6fe45f5d25496e62c4c",
      "size": 529776,
      "uid": 61021,
      "gid": 61021,
      "mode": 320
    },
    "/var/lib/loopn-worker/runtime/codex-code-mode-host": {
      "sha256": "8724d73ec190536233ab4628d24a071bfbcf27e5124f08fe35129f26fe48b916",
      "size": 74277776,
      "uid": 61021,
      "gid": 61021,
      "mode": 320
    },
    "/var/lib/loopn-worker/runtime/codex": {
      "sha256": "399ff69c431c066e40de318fba45c2b07f45a76b19939d247ee4828fc70c4215",
      "size": 296865480,
      "uid": 61021,
      "gid": 61021,
      "mode": 320
    }
  },
  "receipt_directory_catalogue": {
    "/etc/loopn-m2": {
      "uid": 0,
      "gid": 61022,
      "mode": 488
    },
    "/opt/loopn": {
      "uid": 0,
      "gid": 0,
      "mode": 493
    },
    "/var/lib/loopn-controller": {
      "uid": 61020,
      "gid": 61020,
      "mode": 448
    },
    "/var/lib/loopn-controller/acceptance": {
      "uid": 61020,
      "gid": 61020,
      "mode": 448
    },
    "/var/lib/loopn-controller/credentials": {
      "uid": 61020,
      "gid": 61020,
      "mode": 448
    },
    "/var/lib/loopn-worker": {
      "uid": 61021,
      "gid": 61021,
      "mode": 448
    },
    "/var/lib/loopn-worker/jobs": {
      "uid": 61021,
      "gid": 61021,
      "mode": 448
    },
    "/var/lib/loopn-worker/runtime": {
      "uid": 61021,
      "gid": 61021,
      "mode": 448
    },
    "/var/lib/loopn-worker/runtime/codex-resources": {
      "uid": 61021,
      "gid": 61021,
      "mode": 448
    },
    "/var/lib/loopn-worker/auth": {
      "uid": 61021,
      "gid": 61021,
      "mode": 448
    },
    "/var/lib/loopn-worker/relay": {
      "uid": 61021,
      "gid": 61021,
      "mode": 448
    },
    "/var/lib/loopn-worker/ledger": {
      "uid": 61021,
      "gid": 61021,
      "mode": 448
    },
    "/var/lib/loopn-worker/policy": {
      "uid": 61021,
      "gid": 61021,
      "mode": 448
    },
    "/var/lib/loopn-worker/.loopn-policy": {
      "uid": 61021,
      "gid": 61021,
      "mode": 448
    },
    "/var/lib/loopn-worker/.config": {
      "uid": 61021,
      "gid": 61021,
      "mode": 448
    },
    "/var/lib/loopn-worker/.local": {
      "uid": 61021,
      "gid": 61021,
      "mode": 448
    },
    "/var/lib/loopn-worker/.local/share": {
      "uid": 61021,
      "gid": 61021,
      "mode": 448
    },
    "/var/lib/loopn-worker/.local/share/containers": {
      "uid": 61021,
      "gid": 61021,
      "mode": 448
    },
    "/run/loopn-m2-worker": {
      "uid": 0,
      "gid": 0,
      "mode": 493
    },
    "/run/loopn-m2-worker/private": {
      "uid": 61021,
      "gid": 61021,
      "mode": 448
    },
    "/opt/loopn/bin": {
      "uid": 0,
      "gid": 0,
      "mode": 493
    },
    "/opt/loopn/loopn": {
      "uid": 0,
      "gid": 0,
      "mode": 493
    },
    "/opt/loopn/ops": {
      "uid": 0,
      "gid": 0,
      "mode": 493
    },
    "/opt/loopn/policy": {
      "uid": 0,
      "gid": 0,
      "mode": 493
    },
    "/opt/loopn/loopn/engineering": {
      "uid": 0,
      "gid": 0,
      "mode": 493
    },
    "/opt/loopn/ops/reviewed": {
      "uid": 0,
      "gid": 0,
      "mode": 493
    },
    "/opt/loopn/policy/acceptance": {
      "uid": 0,
      "gid": 0,
      "mode": 493
    },
    "/opt/loopn/policy/runtime": {
      "uid": 0,
      "gid": 0,
      "mode": 493
    }
  }
}
''')
BASE_RECEIPT='/etc/loopn-m2/scope-a-receipt.json'
ROOT='/etc/loopn-m2/scope-a-recovery'
PRIVATE=ROOT+'/private'
WORKER=61021
CONTROLLER=61020
IPC=61022
FIRST,LAST=200000,265535
HOME='/var/lib/loopn-worker'
GRAPH=HOME+'/.local/share/containers/storage'
RUN='/run/loopn-m2-worker/private/containers'
UNIT='loopn-m2-image-stage.service'
WORKER_UNITS=('loopn-m2-worker.service','loopn-m2-worker.socket')
CGROUP='/sys/fs/cgroup/system.slice/'+UNIT
HELPERS=('/usr/bin/podman','/usr/bin/python3','/usr/bin/conmon','/usr/bin/crun','/usr/bin/newuidmap','/usr/bin/newgidmap')
UNIT_BASES=('/etc/systemd/system.control','/run/systemd/system.control','/run/systemd/transient',
    '/etc/systemd/system','/run/systemd/system','/etc/systemd/system.attached','/run/systemd/system.attached',
    '/usr/local/lib/systemd/system','/usr/lib/systemd/system','/lib/systemd/system',
    '/run/systemd/generator','/run/systemd/generator.early','/run/systemd/generator.late')
IMAGE='docker.io/library/python@sha256:3d361d7fea344d55ac7a0f51ed7faa99213808ccc96fc9b9170adb95b6570b96'
IMAGE_ID='720762d97dcd513c0e9e578cbc6cd97bb633f8f9e268ef75b73fd4f4621ea200'
CONFIG_FILES=('/etc/loopn-m2/host-helpers.json','/etc/loopn-m2/image-process.json',
    HOME+'/.loopn-policy/containers.conf',HOME+'/.loopn-policy/storage.conf')
PHASES=('I20_IDENTITY','I21_POLICY','I22_CONFIGURATION','I23_HELPERS','I30_PULL',
    'I31_PULL_EXIT','I40_INSPECT','I41_INSPECT_EXIT','I42_IMAGE_ID','I43_DONE')
ENV={'PATH':'/usr/sbin:/usr/bin:/sbin:/bin','LANG':'C.UTF-8'}
PROPERTIES='LoadState,ActiveState,UnitFileState,Transient,Description,User,Group,DropInPaths,FragmentPath,ControlGroup,MainPID,Result,ExecMainCode,ExecMainStatus,Restart,KillMode,Delegate,TasksMax,MemoryMax,CPUQuotaPerSecUSec,RuntimeMaxUSec,TimeoutStopUSec,SendSIGKILL,Type,SupplementaryGroups,WorkingDirectory,UMask'


class Stop(Exception):
    def __init__(self,check_id,reason='CHECK_REJECTED', *, expected=None,observed=None):
        super().__init__(check_id);self.check_id=check_id;self.reason=reason
        self.expected=expected or {'condition_satisfied':True};self.observed=observed or {'condition_satisfied':False}


class MutationState:
    def __init__(self):self.begun=False;self.uncertain=False;self.sealed=False;self.completed=False


def observation_reason(error,check_id=''):
    if isinstance(error,Stop):return error.reason
    if isinstance(error,FileNotFoundError):
        return 'MISSING_PREREQUISITE' if check_id.startswith(('R03_HELPER_','R08_QUERY_PROGRAM_')) else 'MISSING_REQUIRED_OBJECT'
    if isinstance(error,PermissionError):return 'PERMISSION_DENIED'
    if isinstance(error,subprocess.TimeoutExpired):return 'TIMEOUT'
    return 'OBSERVATION_UNAVAILABLE'


def canonical(value):return json.dumps(value,sort_keys=True,separators=(',',':'),ensure_ascii=False).encode()
def digest(raw):return hashlib.sha256(raw).hexdigest()
def is_sha(value):return type(value) is str and re.fullmatch('[0-9a-f]{64}',value) is not None
def need(condition,check_id,reason='CHECK_REJECTED'):
    if not condition:raise Stop(check_id,reason)
def unique(pairs):
    result={}
    for key,value in pairs:
        need(key not in result,'JSON_DUPLICATE_FIELD');result[key]=value
    return result
def decode(raw,check_id='JSON_SCHEMA'):
    try:return json.loads(raw,object_pairs_hook=unique,parse_constant=lambda _:(_ for _ in ()).throw(ValueError()))
    except (ValueError,UnicodeError,TypeError):raise Stop(check_id,'INVALID_JSON') from None
def stamp(s):return (s.st_dev,s.st_ino,s.st_size,s.st_mtime_ns,s.st_ctime_ns,s.st_uid,s.st_gid,s.st_mode,s.st_nlink)
def write_all(fd,raw):
    view=memoryview(raw)
    while view:
        count=os.write(fd,view);need(count>0,'JOURNAL_WRITE','WRITE_INTERRUPTED');view=view[count:]


class FS:
    """Descriptor-relative no-follow IO; alternative anchor is test injection only.

    CLI always constructs FS('/') and has no root, owner or trust override.
    """
    def __init__(self,anchor='/'):self.anchor=str(anchor)
    def inspect(self,fd,path):return os.fstat(fd)
    def owners(self,path):
        if path==HOME or path.startswith(HOME+'/') or path.startswith('/run/loopn-m2-worker/private'):
            return {0,WORKER}
        if path.startswith('/var/lib/loopn-controller'):return {0,CONTROLLER}
        if path.startswith('/sys/fs/cgroup/system.slice/loopn-m2-'):return {0,WORKER}
        return {0}
    def parts(self,path):
        need(type(path) is str and path.startswith('/') and not path.startswith('//') and str(PurePosixPath(path))==path and '..' not in PurePosixPath(path).parts,'FS_CANONICAL_PATH')
        return PurePosixPath(path).parts[1:]
    def system_alias(self,path):
        # Existing Scope A unit search includes Ubuntu's usr-merged /lib.
        # Permit only this root-owned, exact platform alias; no general resolve.
        if path=='/lib' or path.startswith('/lib/'):
            fd=os.open(self.anchor,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW|os.O_CLOEXEC)
            try:
                s=os.stat('lib',dir_fd=fd,follow_symlinks=False)
                if stat.S_ISLNK(s.st_mode):
                    need(s.st_uid==0 and os.readlink('lib',dir_fd=fd) in ('usr/lib','/usr/lib'),'SYSTEM_LIB_ALIAS')
                    return '/usr/lib'+path[4:]
            finally:os.close(fd)
        return path
    @contextmanager
    def directory(self,path, *, owners=None):
        path=self.system_alias(path)
        parts=self.parts(path);fd=os.open(self.anchor,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW|os.O_CLOEXEC);held=[]
        try:
            for i,name in enumerate(('',*parts)):
                current='/' if i==0 else '/'+ '/'.join(parts[:i])
                if i:
                    child=os.open(name,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW|os.O_CLOEXEC,dir_fd=fd)
                    s=os.fstat(child);held.append((fd,name,s.st_dev,s.st_ino));fd=child
                info=self.inspect(fd,current);allowed=owners if owners is not None else self.owners(current)
                if not stat.S_ISDIR(info.st_mode) or info.st_uid not in allowed or info.st_mode&0o022:
                    raise Stop('DIRECTORY_CUSTODY','UNSAFE_DIRECTORY_CUSTODY',
                        expected={'literal_directory':True,'owner_allowed':True,'group_or_other_writable':False},
                        observed={'literal_directory':stat.S_ISDIR(info.st_mode),'owner_allowed':info.st_uid in allowed,'group_or_other_writable':bool(info.st_mode&0o022)})
            yield fd
            for parent,name,dev,ino in held:
                s=os.stat(name,dir_fd=parent,follow_symlinks=False)
                need(stat.S_ISDIR(s.st_mode) and (s.st_dev,s.st_ino)==(dev,ino),'DIRECTORY_ENTRY_CHANGED')
        finally:
            os.close(fd)
            for parent,_,_,_ in reversed(held):os.close(parent)
    def record_dir(self,path):
        with self.directory(path) as fd:
            s=self.inspect(fd,path)
            return {'path':path,'dev':s.st_dev,'ino':s.st_ino,'uid':s.st_uid,'gid':s.st_gid,'mode':stat.S_IMODE(s.st_mode)}
    def var_tmp_capacity(self):
        """Read capacity only. Never trust, list, create or load /var/tmp content.

        The public sticky leaf is the sole exception; /var and all ordinary
        directory users retain directory()'s existing custody requirements.
        """
        path='/var/tmp'
        def identity(s):return s.st_dev,s.st_ino,s.st_uid,s.st_gid,s.st_mode
        with self.directory('/var') as parent:
            initial=os.stat('tmp',dir_fd=parent,follow_symlinks=False)
            need(stat.S_ISDIR(initial.st_mode),'VAR_TMP_LITERAL_DIRECTORY')
            fd=os.open('tmp',os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW|os.O_CLOEXEC,dir_fd=parent)
            try:
                before=self.inspect(fd,path);mode=stat.S_IMODE(before.st_mode)
                conditions={'literal_directory':stat.S_ISDIR(before.st_mode),'root_owner':before.st_uid==0,
                    'root_group':before.st_gid==0,'mode_allowed':not mode&0o022 or mode==0o1777}
                if not all(conditions.values()):
                    raise Stop('VAR_TMP_CAPACITY_CUSTODY','UNSAFE_DIRECTORY_CUSTODY',
                        expected=dict.fromkeys(conditions,True),observed=conditions)
                need((initial.st_dev,initial.st_ino)==(before.st_dev,before.st_ino),'VAR_TMP_IDENTITY_CHANGED')
                capacity=os.fstatvfs(fd)
                need(identity(before)==identity(self.inspect(fd,path)),'VAR_TMP_IDENTITY_CHANGED')
                entry=os.stat('tmp',dir_fd=parent,follow_symlinks=False)
                need(stat.S_ISDIR(entry.st_mode) and (entry.st_dev,entry.st_ino)==(before.st_dev,before.st_ino),'VAR_TMP_ENTRY_CHANGED')
                return capacity
            finally:os.close(fd)
    def read(self,path,limit=2*1024*1024, *, owners=None,exact_mode=None,keep=True):
        parent,name=path.rsplit('/',1);parent=parent or '/'
        with self.directory(parent,owners=owners) as directory:
            initial=os.stat(name,dir_fd=directory,follow_symlinks=False)
            need(stat.S_ISREG(initial.st_mode) and initial.st_nlink==1,'FILE_CUSTODY','REGULAR_SINGLE_LINK_REQUIRED')
            fd=os.open(name,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK|os.O_CLOEXEC,dir_fd=directory)
            try:
                before=self.inspect(fd,path);allowed=owners if owners is not None else self.owners(path)
                need((before.st_dev,before.st_ino)==(initial.st_dev,initial.st_ino),'FILE_ENTRY_CHANGED')
                need(stat.S_ISREG(before.st_mode) and before.st_nlink==1,'FILE_CUSTODY','REGULAR_SINGLE_LINK_REQUIRED')
                need(before.st_uid in allowed and not before.st_mode&0o022,'FILE_CUSTODY','OWNER_OR_MODE_DIFFERS')
                need(exact_mode is None or stat.S_IMODE(before.st_mode)==exact_mode,'FILE_CUSTODY','EXACT_MODE_DIFFERS')
                need(0<=before.st_size<=limit,'FILE_SIZE_BOUND')
                data=[];h=hashlib.sha256();count=0;end=time.monotonic()+45
                while True:
                    need(time.monotonic()<end,'FILE_HASH_DEADLINE')
                    block=os.read(fd,min(1024*1024,limit+1-count))
                    if not block:break
                    count+=len(block);need(count<=limit,'FILE_SIZE_BOUND');h.update(block)
                    if keep:data.append(block)
                entry=os.stat(name,dir_fd=directory,follow_symlinks=False)
                need(stat.S_ISREG(entry.st_mode) and (entry.st_dev,entry.st_ino)==(before.st_dev,before.st_ino),'FILE_ENTRY_CHANGED')
                need(count==before.st_size and stamp(before)==stamp(self.inspect(fd,path)),'FILE_CHANGED_DURING_READ')
                need('security.capability' not in os.listxattr(fd),'FILE_CAPABILITY_UNEXPECTED')
                record={'path':path,'dev':before.st_dev,'ino':before.st_ino,'uid':before.st_uid,'gid':before.st_gid,
                    'mode':stat.S_IMODE(before.st_mode),'sha256':h.hexdigest(),'size':count}
                return b''.join(data),record
            finally:os.close(fd)
    def exists(self,path, *, owners=None):
        parent,name=path.rsplit('/',1)
        try:
            with self.directory(parent or '/',owners=owners) as fd:os.stat(name,dir_fd=fd,follow_symlinks=False)
            return True
        except FileNotFoundError:return False
    def entries(self,path,limit=4096):
        with self.directory(path) as fd:
            before=self.inspect(fd,path);names=[];end=time.monotonic()+5
            with os.scandir(fd) as entries:
                for entry in entries:
                    need(len(names)<limit and time.monotonic()<end,'DIRECTORY_ENTRY_BOUND');names.append(entry.name)
            need(stamp(before)==stamp(self.inspect(fd,path)),'DIRECTORY_CHANGED_DURING_READ')
            return sorted(names)
    def storage(self,path):
        if not self.exists(path):return {'state':'ABSENT'}
        row=self.record_dir(path)
        conditions={'worker_owner':row['uid']==WORKER,'worker_group':row['gid']==WORKER,'mode_0700':row['mode']==0o700}
        if not all(conditions.values()):raise Stop('STORAGE_CUSTODY',expected=dict.fromkeys(conditions,True),observed=conditions)
        need(not self.entries(path),'STORAGE_NOT_EMPTY','EXISTING_STORAGE_REQUIRES_REVIEW')
        return {'state':'VERIFIED_EMPTY','identity':row}
    def kernel(self,path,limit=65536):
        # Fixed kernel metadata paths only, never cmdline/environ/fd contents.
        proc=re.fullmatch(r'/proc/([0-9]+)/(status|cgroup)',path)
        need(proc is not None or path.startswith('/sys/fs/cgroup/'),'KERNEL_PATH')
        with self.directory('/proc' if proc else path.rsplit('/',1)[0]) as parent:
            directory=parent;child=None
            try:
                if proc:
                    child=os.open(proc[1],os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW|os.O_CLOEXEC,dir_fd=parent);directory=child
                    need(not os.fstat(child).st_mode&0o022,'PROCESS_DIRECTORY_CUSTODY')
                fd=os.open(proc[2] if proc else path.rsplit('/',1)[1],os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK|os.O_CLOEXEC,dir_fd=directory)
                try:
                    data=os.read(fd,limit+1);need(len(data)<=limit,'KERNEL_OUTPUT_BOUND');return data
                finally:os.close(fd)
            finally:
                if child is not None:os.close(child)
    def header(self,path,count=64):
        parent,name=path.rsplit('/',1)
        with self.directory(parent) as directory:
            fd=os.open(name,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK|os.O_CLOEXEC,dir_fd=directory)
            try:
                before=self.inspect(fd,path);need(stat.S_ISREG(before.st_mode),'HELPER_HEADER_TYPE')
                raw=os.read(fd,count);need(stamp(before)==stamp(self.inspect(fd,path)),'HELPER_HEADER_CHANGED');return raw
            finally:os.close(fd)
    def proc_names(self):
        with self.directory('/proc') as fd:
            names=[]
            with os.scandir(fd) as entries:
                for entry in entries:need(len(names)<16384,'PROCESS_ENUMERATION_BOUND');names.append(entry.name)
            return sorted(n for n in names if n.isdigit())
    def canonical_helper(self,path):
        if path!='/usr/bin/python3':return path
        # Only the pre-existing Python launcher symlink is allowed, confined
        # to /usr/bin and then opened no-follow. Never resolve another helper.
        with self.directory('/usr/bin') as fd:
            try:target=os.readlink('python3',dir_fd=fd)
            except OSError as error:
                if error.errno==errno.EINVAL:return path
                raise
        need(re.fullmatch(r'python3\.[0-9]+',target) is not None,'PYTHON_LAUNCHER_TARGET')
        return '/usr/bin/'+target
    def mkdir_new(self,path,uid,gid,mode,created=None):
        parent,name=path.rsplit('/',1)
        with self.directory(parent) as fd:
            os.mkdir(name,0o700,dir_fd=fd)
            if created is not None:created()
            child=os.open(name,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW|os.O_CLOEXEC,dir_fd=fd)
            try:
                need(self.inspect(child,path).st_uid==os.geteuid(),'NEW_DIRECTORY_CUSTODY')
                os.fchown(child,uid,gid);os.fchmod(child,mode);os.fsync(child);os.fsync(fd)
            finally:os.close(child)
    def socket_record(self,path):
        parent,name=path.rsplit('/',1)
        with self.directory(parent) as fd:
            s=os.stat(name,dir_fd=fd,follow_symlinks=False)
            need(stat.S_ISSOCK(s.st_mode) and s.st_uid==0 and s.st_gid==IPC and stat.S_IMODE(s.st_mode)==0o660,'BROKER_SOCKET_CUSTODY')
            return (s.st_dev,s.st_ino)
    def new_file(self,path,raw,uid=0,gid=0,mode=0o600):
        need(type(raw) is bytes and len(raw)<=4*1024*1024,'NEW_FILE_BOUND')
        parent,name=path.rsplit('/',1)
        with self.directory(parent) as directory:
            fd=os.open(name,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW|os.O_CLOEXEC,0o600,dir_fd=directory)
            try:write_all(fd,raw);os.fchown(fd,uid,gid);os.fchmod(fd,mode);os.fsync(fd)
            finally:os.close(fd)
            os.fsync(directory)
    def atomic_new(self,path,raw,uid=0,gid=0,mode=0o600):
        """Publish a new name without replacement. Interrupted temps stay put."""
        parent,name=path.rsplit('/',1);temporary='.pending-'+secrets.token_hex(16)
        self.new_file(parent+'/'+temporary,raw,uid,gid,mode)
        with self.directory(parent) as fd:
            before=os.stat(temporary,dir_fd=fd,follow_symlinks=False)
            need(stat.S_ISREG(before.st_mode) and before.st_nlink==1,'NEW_RECORD_CUSTODY')
            os.link(temporary,name,src_dir_fd=fd,dst_dir_fd=fd,follow_symlinks=False)
            os.fsync(fd)
            after=os.stat(temporary,dir_fd=fd,follow_symlinks=False)
            need((before.st_dev,before.st_ino)==(after.st_dev,after.st_ino) and after.st_nlink==2,'NEW_RECORD_CHANGED')
            os.unlink(temporary,dir_fd=fd);os.fsync(fd)
    def metadata_tree(self,path,seconds=30,limit=200000):
        """No-follow metadata digest, not an image content-hash attestation."""
        h=hashlib.sha256();count=0;end=time.monotonic()+seconds
        with self.directory(path) as rootfd:
            s=self.inspect(rootfd,path)
            boundary={'path':path,'dev':s.st_dev,'ino':s.st_ino,'uid':s.st_uid,'gid':s.st_gid,'mode':stat.S_IMODE(s.st_mode)}
            need((boundary['uid'],boundary['gid'],boundary['mode'])==(WORKER,WORKER,0o700),'STORAGE_BOUNDARY_CUSTODY')
            def walk(fd,relative,depth=0):
                nonlocal count
                need(depth<=64,'STORAGE_TREE_DEPTH');start=os.fstat(fd);names=[]
                with os.scandir(fd) as entries:
                    for entry in entries:
                        need(len(names)<limit-count and time.monotonic()<end,'STORAGE_TREE_BOUND');names.append(entry.name)
                names.sort()
                for name in names:
                    count+=1;need(count<=limit and time.monotonic()<end,'STORAGE_TREE_BOUND')
                    s=os.stat(name,dir_fd=fd,follow_symlinks=False);p=relative+'/'+name
                    need(stat.S_ISDIR(s.st_mode) or stat.S_ISREG(s.st_mode) or stat.S_ISLNK(s.st_mode),'STORAGE_ENTRY_TYPE')
                    h.update(canonical([p,*stamp(s)])+b'\n')
                    if stat.S_ISDIR(s.st_mode):
                        child=os.open(name,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW|os.O_CLOEXEC,dir_fd=fd)
                        try:
                            need(stamp(s)==stamp(os.fstat(child)),'STORAGE_CHANGED');walk(child,p,depth+1)
                        finally:os.close(child)
                    need(stamp(s)==stamp(os.stat(name,dir_fd=fd,follow_symlinks=False)),'STORAGE_CHANGED')
                need(stamp(start)==stamp(os.fstat(fd)),'STORAGE_CHANGED')
            walk(rootfd,'')
            need(self.record_dir(path)==boundary,'STORAGE_BOUNDARY_CHANGED')
        return {'boundary':boundary,'entries':count,'metadata_sha256':h.hexdigest(),'image_bytes_hashed':False}


def hints(raw):
    patterns=(('NAMESPACE_OR_MAPPING',rb'newuidmap|newgidmap|user namespace|cannot clone'),
        ('STORAGE_OR_PERMISSION',rb'permission denied|graphroot|storage driver|no space left'),
        ('RATE_LIMIT',rb'toomanyrequests|rate limit|\b429\b'),('NETWORK_OR_TLS',rb'certificate|\btls\b|no such host|network is unreachable|i/o timeout'))
    return [name for name,pattern in patterns if re.search(pattern,raw,re.I)]


def capture(argv, *, seconds=10,stdout_limit=65536,stderr_limit=65536,env=None,cwd='/',live=None):
    """Bound both pipes while draining; no raw stderr is returned or retained."""
    proc=subprocess.Popen(tuple(argv),stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.PIPE,
        env=ENV if env is None else env,cwd=cwd,close_fds=True,start_new_session=True)
    start=time.clock_gettime(time.CLOCK_BOOTTIME);until=time.monotonic()+seconds
    output=bytearray();error=bytearray()
    try:
        with selectors.DefaultSelector() as selector:
            for channel,stream in (('out',proc.stdout),('err',proc.stderr)):
                os.set_blocking(stream.fileno(),False);selector.register(stream,selectors.EVENT_READ,channel)
            while selector.get_map() or proc.poll() is None:
                need(time.monotonic()<until and time.clock_gettime(time.CLOCK_BOOTTIME)-start<seconds,'PROCESS_DEADLINE','TIMEOUT')
                if live is not None:need(live(),'FOREGROUND_SESSION_LOST')
                for key,_ in selector.select(min(.1,max(0,until-time.monotonic()))):
                    block=os.read(key.fd,8192)
                    if not block:selector.unregister(key.fileobj);continue
                    target=output if key.data=='out' else error;bound=stdout_limit if key.data=='out' else stderr_limit
                    need(len(target)+len(block)<=bound,'STDOUT_BOUND' if key.data=='out' else 'STDERR_BOUND','OUTPUT_LIMIT')
                    target.extend(block)
            code=proc.wait(timeout=max(.001,until-time.monotonic()))
        return {'code':code,'stdout':bytes(output),'stderr_hints':hints(error)}
    finally:
        if proc.poll() is None:
            try:os.killpg(proc.pid,signal.SIGKILL)
            except ProcessLookupError:pass
            try:proc.wait(timeout=2)
            except subprocess.TimeoutExpired:pass
        proc.stdout.close();proc.stderr.close()
        for i in range(len(error)):error[i]=0


class Host:
    def __init__(self,fs):self.fs=fs
    def command(self,argv,seconds=10,limit=1024*1024):
        need(argv[0] in ('/usr/bin/systemctl','/usr/bin/dpkg-query','/usr/bin/getent','/usr/bin/passwd'),'FIXED_QUERY_PROGRAM')
        _,record=self.fs.read(argv[0],128*1024**2,keep=False)
        need(record['uid']==0 and record['mode']&0o111 and record['mode']&0o6000 in ((0,0o4000) if argv[0]=='/usr/bin/passwd' else (0,)),'QUERY_PROGRAM_CUSTODY')
        return capture(argv,seconds=seconds,stdout_limit=limit)
    def unit(self,name):
        need(name in (*WORKER_UNITS,UNIT),'FIXED_UNIT_NAME')
        value=self.command(('/usr/bin/systemctl','show',name,'--property='+PROPERTIES,'--no-pager'),seconds=5,limit=8192)
        rows={}
        for line in value['stdout'].decode('utf-8','strict').splitlines():
            if '=' in line:
                key,item=line.split('=',1);need(key not in rows,'UNIT_DUPLICATE_FIELD');rows[key]=item
        need(value['code']==0 or rows.get('LoadState')=='not-found','UNIT_QUERY_UNAVAILABLE')
        return rows
    def components(self,pins):
        # Only reached after every installed source byte/custody check passed.
        need(self.fs.anchor=='/','SOURCE_IMPORT_REAL_HOST_ONLY')
        sys.path.insert(0,'/opt/loopn')
        from loopn.engineering.installation import local_worker_components
        return local_worker_components(pins)


class Checks:
    def __init__(self):self.rows=[]
    def run(self,check_id,operation):
        try:value=operation()
        except Exception as error:
            reason=observation_reason(error,check_id)
            row={'check_id':check_id,'status':'FAIL','reason':reason}
            if isinstance(error,Stop):row.update(expected=error.expected,observed=error.observed,condition_id=error.check_id)
            elif isinstance(error,(FileNotFoundError,PermissionError,subprocess.TimeoutExpired)):
                row.update(expected={'observation_available':True},observed={'observation_available':False})
            self.rows.append(row);return None
        self.rows.append({'check_id':check_id,'status':'PASS'});return value
    def skip(self,check_id):self.rows.append({'check_id':check_id,'status':'SKIP','reason':'DEPENDENCY_NOT_VERIFIED'})
    def require(self):need(all(r['status']=='PASS' for r in self.rows),'VERIFICATION_REJECTED','CURRENT_STATE_NOT_VERIFIED')


def validate_receipt(receipt):
    need(type(receipt) is dict and set(receipt)=={'schema','plan_sha256','source_digest','status','actions','files','directories'},'R01_SCHEMA')
    need(receipt['schema']=='loopn.scope-a-receipt.v1' and receipt['status']=='PARTIAL','R01_PARTIAL_REQUIRED')
    need(receipt['plan_sha256']==CONTRACT['plan_sha256'] and receipt['source_digest']==CONTRACT['source_digest'],'R01_BASELINE')
    expected=CONTRACT['expected_actions'];actions=receipt['actions']
    need(type(actions) is list and len(actions)==len(expected),'R01_ACTION_COUNT')
    for i,(row,name) in enumerate(zip(actions,expected)):
        need(type(row) is dict and row=={'operation':name,'state':'INTENT' if i==len(expected)-1 else 'OBSERVED'},'R01_ACTION_'+format(i+1,'03d'))
    for field,table in (('files','receipt_file_catalogue'),('directories','receipt_directory_catalogue')):
        catalogue=CONTRACT[table];records=receipt[field];extra={'sha256','size'} if field=='files' else set()
        need(type(records) is list and len(records)==len(catalogue),'R01_'+field.upper()+'_COUNT')
        seen=set()
        for row in records:
            need(type(row) is dict and set(row)=={'path','dev','ino','uid','gid','mode'}|extra,'R01_RECORD_SCHEMA')
            path=row['path'];need(type(path) is str and path in catalogue and path not in seen,'R01_RECORD_SET');seen.add(path)
            need(type(row['dev']) is int and row['dev']>=0 and type(row['ino']) is int and row['ino']>0,'R01_OBJECT_IDENTITY')
            need(all(type(row[k]) is type(v) and row[k]==v for k,v in catalogue[path].items()),'R01_FROZEN_RECORD')
    return receipt


class Verifier:
    def __init__(self,fs,host):self.fs,self.host=fs,host;self.checks=Checks()
    def file(self,path,expected,old=None):
        _,record=self.fs.read(path,limit=max(expected.get('size',0),2*1024*1024),keep=False)
        conditions={k+'_matches':record[k]==v for k,v in expected.items()}
        if not all(conditions.values()):raise Stop('FILE_PIN_OR_METADATA','PIN_OR_METADATA_DIFFERS',expected=dict.fromkeys(conditions,True),observed=conditions)
        if old is not None:need(record==old,'RECORDED_FILE_IDENTITY','OBJECT_REPLACED_OR_CHANGED')
        return record
    def directory(self,path,expected,old=None):
        record=self.fs.record_dir(path);conditions={k+'_matches':record[k]==v for k,v in expected.items()}
        if not all(conditions.values()):raise Stop('DIRECTORY_METADATA',expected=dict.fromkeys(conditions,True),observed=conditions)
        if old is not None:need(record==old,'RECORDED_DIRECTORY_IDENTITY')
        return record
    def source_set(self):
        expected={p[len('/opt/loopn/'):] for p in CONTRACT['receipt_file_catalogue'] if p.startswith('/opt/loopn/')}
        actual=set()
        def walk(path,relative):
            for name in self.fs.entries(path):
                full=path+'/'+name;rel=relative+'/'+name if relative else name
                if rel in expected:actual.add(rel);continue
                need(any(p.startswith(rel+'/') for p in expected),'UNLISTED_INSTALLED_ENTRY')
                walk(full,rel)
        walk('/opt/loopn','');need(actual==expected,'EXACT_INSTALLED_FILE_SET')
    def helper_map(self):
        raw,row=self.fs.read(CONFIG_FILES[0],32768,exact_mode=0o440);pins=decode(raw)
        need(type(pins) is dict and set(pins)==set(HELPERS) and all(is_sha(v) for v in pins.values()),'HELPER_MAP_SCHEMA')
        need((row['uid'],row['gid'])==(0,IPC),'HELPER_MAP_CUSTODY')
        return pins,row
    def helper(self,path,pins):
        target=self.fs.canonical_helper(path);_,row=self.fs.read(target,128*1024**2,keep=False)
        mapping=path in ('/usr/bin/newuidmap','/usr/bin/newgidmap')
        need(row['uid']==0 and row['mode']&0o6000==(0o4000 if mapping else 0) and row['mode']&0o111,'HELPER_PRIVILEGES')
        need(pins is not None and row['sha256']==pins[path],'HELPER_HASH','ENROLLED_HELPER_HASH_DIFFERS')
        data=self.fs.header(target)
        need(len(data)>=64 and data[:7]==b'\x7fELF\x02\x01\x01' and int.from_bytes(data[18:20],'little')==62,'HELPER_ELF')
        value=self.host.command(('/usr/bin/dpkg-query','--search',target),seconds=3,limit=4096)
        need(value['code']==0 and value['stdout'],'HELPER_PACKAGE')
        return row
    def generated_file(self,path,content):
        uid,gid,mode=(0,IPC,0o440) if path.startswith('/etc/') else (WORKER,WORKER,0o600)
        actual,row=self.fs.read(path,32768,exact_mode=mode)
        need(actual==content,'GENERATED_POLICY_BYTES','FROZEN_GENERATED_POLICY_DIFFERS')
        need((row['uid'],row['gid'])==(uid,gid),'GENERATED_POLICY_CUSTODY')
        return row
    def generated(self,source_ok,collect=False):
        c=self.checks if collect else Checks()
        mapping=c.run('R03_HELPER_MAP',self.helper_map);pins=mapping[0] if mapping else None
        records=[mapping[1]] if mapping else [];helpers=[]
        for i,path in enumerate(HELPERS):
            if pins is None:c.skip('R03_HELPER_'+str(i+1));continue
            row=c.run('R03_HELPER_'+str(i+1),lambda p=path:self.helper(p,pins))
            if row:helpers.append(row)
        expected=None
        if source_ok and pins is not None:
            def derive():
                binding,_,_,_,process=self.host.components(pins)
                return {CONFIG_FILES[1]:canonical({'schema':'loopn.approved-image-stage.v1','process':{**process.__dict__,'binding':binding.__dict__}}),
                    CONFIG_FILES[2]:process.configuration['containers.conf'],CONFIG_FILES[3]:process.configuration['storage.conf']}
            expected=c.run('R03_POLICY_RECIPE',derive)
        else:c.skip('R03_POLICY_RECIPE')
        c.run('R03_CONFIGURATION_SET',lambda:need(self.fs.entries(HOME+'/.loopn-policy')==['containers.conf','storage.conf'],'CONFIGURATION_SET'))
        for i,path in enumerate(CONFIG_FILES[1:],2):
            if expected is None:c.skip('R03_POLICY_'+str(i));continue
            row=c.run('R03_POLICY_'+str(i),lambda p=path:self.generated_file(p,expected[p]))
            if row:records.append(row)
        if not collect:c.require()
        return {'pins':pins,'files':records,'helpers':helpers}
    def nss(self):
        raw,_=self.fs.read('/etc/nsswitch.conf',65536)
        seen=set()
        for line in raw.decode().splitlines():
            text=line.split('#',1)[0]
            if ':' not in text:continue
            name,providers=text.split(':',1);name=name.strip()
            if name in ('passwd','group','initgroups','subid'):
                need(name not in seen,'R04_NSS_DUPLICATE');seen.add(name)
                need(all(p in ({'files','systemd'} if name!='subid' else {'files'}) for p in providers.split()),'R04_NSS','EXTERNAL_IDENTITY_PROVIDER_REQUIRES_REVIEW')
        need({'passwd','group'}<=seen,'R04_NSS_REQUIRED_DATABASES')
    def accounts(self,database):
        value=self.host.command(('/usr/bin/getent',database));need(value['code']==0,'ACCOUNT_ENUMERATION')
        rows=[v.split(':') for v in value['stdout'].decode().splitlines() if v]
        need(all(len(r)==(7 if database=='passwd' else 4) and r[2].isdigit() and (database!='passwd' or r[3].isdigit()) for r in rows),'ACCOUNT_DATABASE_SCHEMA')
        need(len({r[0] for r in rows})==len(rows),'ACCOUNT_DUPLICATE_NAME')
        return rows,digest(value['stdout'])
    def role_account(self,name,uid,users):
        hits=[r for r in users if r[0]==name or int(r[2])==uid]
        need(len(hits)==1 and hits[0][0]==name and int(hits[0][2])==int(hits[0][3])==uid and hits[0][5]=='/var/lib/'+name and hits[0][6]=='/usr/sbin/nologin','ROLE_ALLOCATION')
    def password(self,name):
        value=self.host.command(('/usr/bin/passwd','--status',name),limit=4096);words=value['stdout'].split()
        need(value['code']==0 and len(words)>=2 and words[0]==name.encode() and words[1]==b'L','LOCKED_PASSWORD')
    def primary_exclusion(self,users):
        for row in users:
            uid,gid=int(row[2]),int(row[3]);need(not FIRST<=uid<=LAST and not FIRST<=gid<=LAST and gid!=IPC and uid!=IPC,'HOST_ID_EXCLUSION')
            if row[0] not in ('loopn-controller','loopn-worker'):need(uid not in (CONTROLLER,WORKER) and gid not in (CONTROLLER,WORKER),'FOREIGN_ROLE_ID')
    def group_allocation(self,name,gid,members,groups):
        hits=[r for r in groups if r[0]==name or int(r[2])==gid]
        need(len(hits)==1 and hits[0][0]==name and int(hits[0][2])==gid and set(filter(None,hits[0][3].split(',')))==members,'GROUP_ALLOCATION')
    def group_exclusion(self,groups):
        roles={'loopn-controller','loopn-worker','loopn-m2-ipc'}
        for row in groups:
            need(not FIRST<=int(row[2])<=LAST,'GROUP_RANGE_EXCLUSION')
            if row[0] not in roles:need(not set(row[3].split(','))&roles,'EXTRA_ROLE_MEMBERSHIP')
    def subids(self,path):
        data,record=self.fs.read(path,1024*1024);found=0;intervals=[]
        for line in data.decode().splitlines():
            if not line or line.startswith('#'):continue
            f=line.split(':');need(len(f)==3 and f[0] and f[1].isdigit() and f[2].isdigit(),'SUBID_SCHEMA')
            start,count=int(f[1]),int(f[2]);end=start+count-1;need(count>0 and 0<=start<=end<2**32,'SUBID_RANGE')
            intervals.append((start,end))
            if f[0]=='loopn-worker':need((start,count)==(FIRST,65536),'WORKER_SUBIDS');found+=1
            else:
                need(f[0] not in {'loopn-controller','loopn-m2-ipc','61020','61021','61022'} and not(start<=LAST and FIRST<=end)
                    and not any(start<=n<=end for n in (CONTROLLER,WORKER,IPC)),'SUBID_COLLISION')
        ordered=sorted(intervals)
        need(all(ordered[i-1][1]<ordered[i][0] for i in range(1,len(ordered))),'SUBID_GLOBAL_OVERLAP')
        need(found==1,'EXACT_WORKER_SUBIDS');return record['sha256']
    def roles(self,nss_ok):
        c=self.checks;users=groups=None
        if nss_ok:
            users=c.run('R04_PASSWD_DATABASE',lambda:self.accounts('passwd'))
            groups=c.run('R04_GROUP_DATABASE',lambda:self.accounts('group'))
        else:
            c.skip('R04_PASSWD_DATABASE');c.skip('R04_GROUP_DATABASE')
        for i,(name,uid) in enumerate((('loopn-controller',CONTROLLER),('loopn-worker',WORKER)),1):
            if users:c.run('R04_ACCOUNT_'+str(i),lambda n=name,u=uid:self.role_account(n,u,users[0]))
            else:c.skip('R04_ACCOUNT_'+str(i))
            if nss_ok:c.run('R04_PASSWORD_'+str(i),lambda n=name:self.password(n))
            else:c.skip('R04_PASSWORD_'+str(i))
        if users:c.run('R04_PRIMARY_EXCLUSION',lambda:self.primary_exclusion(users[0]))
        else:c.skip('R04_PRIMARY_EXCLUSION')
        for i,(name,gid,members) in enumerate((('loopn-controller',CONTROLLER,set()),('loopn-worker',WORKER,set()),('loopn-m2-ipc',IPC,{'loopn-controller','loopn-worker'})),1):
            if groups:c.run('R04_GROUP_'+str(i),lambda n=name,g=gid,m=members:self.group_allocation(n,g,m,groups[0]))
            else:c.skip('R04_GROUP_'+str(i))
        if groups:c.run('R04_GROUP_EXCLUSION',lambda:self.group_exclusion(groups[0]))
        else:c.skip('R04_GROUP_EXCLUSION')
        sub=[c.run('R04_'+name.upper(),lambda p='/etc/'+name:self.subids(p)) for name in ('subuid','subgid')]
        return {'account_sha256':[v[1] if v else None for v in (users,groups)],'subid_sha256':sub}
    def overrides(self,name,installed):
        stem,kind=name.rsplit('.',1)
        dropins=(name+'.d',kind+'.d',*('-'.join(stem.split('-')[:i])+'-.'+kind+'.d' for i in range(1,len(stem.split('-')))))
        for base in UNIT_BASES:
            if not self.fs.exists(base):continue
            need(not any(self.fs.exists(base+'/'+d) for d in dropins),'R05_UNIT_OVERRIDE')
            if base!='/etc/systemd/system' or not installed:need(not self.fs.exists(base+'/'+name),'R05_UNIT_PATH_CONFLICT')
            for item in self.fs.entries(base):
                if item.endswith(('.wants','.requires','.upholds')):need(not self.fs.exists(base+'/'+item+'/'+name),'R05_UNIT_ACTIVATION_LINK')
    def unit_dormant(self,name):
        self.overrides(name,True);row=self.host.unit(name)
        need(row.get('LoadState')=='loaded' and row.get('ActiveState')=='inactive' and row.get('UnitFileState')=='static'
            and row.get('FragmentPath')=='/etc/systemd/system/'+name and not row.get('DropInPaths'),'DORMANT_WORKER_UNIT')
    def image_unit_absent(self):
        self.overrides(UNIT,False);need(self.host.unit(UNIT).get('LoadState')=='not-found','IMAGE_UNIT_CONFLICT')
    def units(self):
        for i,name in enumerate(WORKER_UNITS,1):self.checks.run('R05_WORKER_UNIT_'+str(i),lambda n=name:self.unit_dormant(n))
        self.checks.run('R05_IMAGE_UNIT',self.image_unit_absent)
        return {'workers_dormant':True,'image_unit_absent':True}
    def process_quiet(self):
        for ident in self.fs.proc_names():
            try:raw=self.fs.kernel('/proc/'+ident+'/status')
            except FileNotFoundError:continue # vanished before observation, no live PID adopted
            fields={line.split(b':',1)[0]:line.split(b':',1)[1] for line in raw.splitlines() if b':' in line}
            need(all(k in fields for k in (b'Uid',b'Gid',b'Groups')),'R05_PROCESS_METADATA_UNAVAILABLE')
            ids=[int(v) for k in (b'Uid',b'Gid',b'Groups') for v in fields[k].split()]
            need(not any(n in (CONTROLLER,WORKER,IPC) or FIRST<=n<=LAST for n in ids),'R05_RELATED_PROCESS_PRESENT')
        return True
    def cgroup_quiet(self,name):
        path='/sys/fs/cgroup/system.slice/'+name
        if self.fs.exists(path):empty_cgroup(self.fs.kernel(path+'/cgroup.events'),'R05_CGROUP_NOT_EMPTY')
    def quiescence(self):
        self.checks.run('R05_PROCESS_SNAPSHOT',self.process_quiet)
        for i,name in enumerate((WORKER_UNITS[0],UNIT),1):
            self.checks.run('R05_CGROUP_'+str(i),lambda n=name:self.cgroup_quiet(n))
        return {'current_quiescence':True}
    def later_absent(self,postflight=False):
        c=self.checks
        absent=('/run/loopn-m2-supervision','/run/loopn-m2-worker/worker.sock','/etc/loopn-m2/enrollment.json','/etc/loopn-m2/run-plan.json',
            '/etc/loopn-m2/pending.json','/etc/loopn-m2/client.json','/var/lib/loopn-controller/acceptance/controller.sqlite',
            HOME+'/policy/worker.json',HOME+'/policy/client.json',HOME+'/.docker',HOME+'/.config/containers',HOME+'/.config/certs.d')
        for i,path in enumerate(absent,1):
            c.run('R06_ABSENT_'+str(i),lambda p=path:need(not self.fs.exists(p),'LATER_SCOPE_OR_AUTH_PRESENT'))
        expected={
            '/var/lib/loopn-controller':{'acceptance','credentials'},
            '/var/lib/loopn-controller/credentials':set(),'/var/lib/loopn-controller/acceptance':set(),
            HOME:{'jobs','runtime','auth','relay','ledger','policy','.loopn-policy','.config','.local'},
            HOME+'/auth':set(),HOME+'/relay':set(),HOME+'/ledger':set(),HOME+'/jobs':set(),HOME+'/policy':set(),HOME+'/.config':set(),
            HOME+'/runtime':{'codex','codex-code-mode-host','codex-resources'},HOME+'/runtime/codex-resources':{'bwrap'},
            HOME+'/.local':{'share'},HOME+'/.local/share':{'containers'},
            '/run/loopn-m2-worker':{'private'},
            '/etc/loopn-m2':{'scope-a-receipt.json','host-helpers.json','image-process.json'}|({'scope-a-recovery'} if postflight else set())}
        for i,(path,names) in enumerate(expected.items(),1):
            c.run('R06_NAMESPACE_'+str(i),lambda p=path,n=names:need(set(self.fs.entries(p))==n,'UNEXPECTED_PRIVATE_NAMESPACE_ENTRY'))
        for label,parent,leaf in (('GRAPH',HOME+'/.local/share/containers','storage'),('RUN','/run/loopn-m2-worker/private','containers')):
            def optional_store(p=parent,n=leaf):
                names=set(self.fs.entries(p));need(names in (set(),{n}) and (not postflight or names=={n}),'UNEXPECTED_STORAGE_PARENT_ENTRY')
            c.run('R06_STORAGE_PARENT_'+label,optional_store)
        return {'later_scope_absent':True,'credential_state_absent':True}
    def prerequisites(self):
        c=self.checks;programs=[]
        c.run('R08_INTERPRETER',lambda:need(sys.version_info[:2]==(3,12) and os.uname().machine=='x86_64','HOST_VERSION'))
        def release():
            raw,_=self.fs.read('/usr/lib/os-release',8192);values={}
            for row in raw.decode().splitlines():
                if '=' in row and not row.startswith('#'):k,v=row.split('=',1);need(k not in values,'OS_RELEASE_DUPLICATE');values[k]=v.strip('"')
            need(values.get('ID')=='ubuntu' and values.get('VERSION_ID')=='24.04','UBUNTU_VERSION')
        c.run('R08_UBUNTU_RELEASE',release)
        def program(path):
            _,row=self.fs.read(path,128*1024**2,keep=False)
            need(row['uid']==0 and row['mode']&0o111 and row['mode']&0o6000 in ((0,0o4000) if path=='/usr/bin/passwd' else (0,)),'PROGRAM_CUSTODY')
            return row
        for i,path in enumerate(('/usr/bin/systemctl','/usr/bin/systemd-run','/usr/bin/dpkg-query','/usr/bin/getent','/usr/bin/passwd'),1):
            row=c.run('R08_QUERY_PROGRAM_'+str(i),lambda p=path:program(p))
            if row:programs.append(row)
        def systemd():
            version=self.host.command(('/usr/bin/systemctl','--version'),limit=4096);words=version['stdout'].split()
            need(version['code']==0 and len(words)>1 and words[0]==b'systemd' and words[1].isdigit() and int(words[1])>=255,'SYSTEMD_VERSION')
        def podman_package():
            version=self.host.command(('/usr/bin/dpkg-query','--show','--showformat=${Version}','podman'),limit=4096)
            need(version['code']==0 and re.fullmatch(rb'4\.9\.3(?:[+~.\-][A-Za-z0-9.+:~\-]+)?',version['stdout'].strip()),'PODMAN_PACKAGE_VERSION')
        c.run('R08_SYSTEMD_VERSION',systemd);c.run('R08_PODMAN_PACKAGE',podman_package)
        c.run('R08_CGROUP_V2',lambda:self.fs.kernel('/sys/fs/cgroup/cgroup.controllers'))
        for i,path in enumerate(('/opt','/var/lib','/var/tmp','/run','/etc/systemd/system'),1):
            def headroom(p=path):
                if p=='/var/tmp':info=self.fs.var_tmp_capacity()
                else:
                    with self.fs.directory(p) as fd:info=os.fstatvfs(fd)
                required=64*1024**2 if p in ('/run','/etc/systemd/system') else 10*1024**3
                need(info.f_bavail*info.f_frsize>=required,'STORAGE_HEADROOM')
            c.run('R08_HEADROOM_'+str(i),headroom)
        return {'host_prerequisites':True,'query_programs':programs}
    def verify(self, *, postflight=False):
        c=self.checks;receipt=None;receipt_sha=None
        def read_receipt():
            raw,row=self.fs.read(BASE_RECEIPT,256*1024,exact_mode=0o600);need((row['uid'],row['gid'])==(0,0),'R01_RECEIPT_CUSTODY')
            return validate_receipt(decode(raw)),row
        read=c.run('R01_PARTIAL_RECEIPT',read_receipt)
        if read is not None:receipt,receipt_row=read;receipt_sha=receipt_row['sha256']
        else:receipt_row=None
        files=[];dirs=[];source_ok=True
        old_files={r['path']:r for r in receipt['files']} if receipt else {}
        old_dirs={r['path']:r for r in receipt['directories']} if receipt else {}
        for i,(path,expected) in enumerate(CONTRACT['receipt_file_catalogue'].items()):
            row=c.run('R02_FILE_'+format(i+1,'03d'),lambda p=path,e=expected:self.file(p,e,old_files.get(p)))
            if row:files.append(row)
            elif path.startswith('/opt/loopn/'):source_ok=False
        for i,(path,expected) in enumerate(CONTRACT['receipt_directory_catalogue'].items()):
            row=c.run('R02_DIRECTORY_'+format(i+1,'03d'),lambda p=path,e=expected:self.directory(p,e,old_dirs.get(p)))
            if row:dirs.append(row)
            elif path=='/opt/loopn' or path.startswith('/opt/loopn/'):source_ok=False
        if receipt is None:c.skip('R02_ORIGINAL_IDENTITIES')
        if c.run('R02_SOURCE_SET',self.source_set) is None:
            source_ok=source_ok and c.rows[-1]['status']=='PASS'
        generated=self.generated(source_ok,collect=True)
        c.run('R04_NSS_PROVIDERS',self.nss);nss_ok=c.rows[-1]['status']=='PASS'
        identities=self.roles(nss_ok)
        unit_state=self.units()
        quiet=self.quiescence()
        later=self.later_absent(postflight)
        stores={}
        for label,path in (('GRAPHROOT',GRAPH),('RUNROOT',RUN)):
            stores[label]=c.run('R07_'+label,lambda p=path:self.fs.metadata_tree(p) if postflight else self.fs.storage(p))
        prerequisites=self.prerequisites()
        if not postflight:c.run('R09_NO_PRIOR_RECOVERY',lambda:need(not self.fs.exists(ROOT),'R09_PRIOR_RECOVERY','PRIOR_RECOVERY_REQUIRES_REVIEW'))
        c.require()
        return {'schema':'loopn.scope-a-recovery-snapshot.v1','receipt_sha256':receipt_sha,'receipt_record':receipt_row,
            'files':files,'directories':dirs,'generated':generated,'identities':identities,'units':unit_state,
            'quiescence':quiet,'later_scope':later,'stores':stores,'prerequisites':prerequisites}


class Journal:
    """Exclusive consumed attempt. Never resumes, replaces or deletes old state."""
    def __init__(self,fs,plan,raw_script,snapshot,nonce,state=None):
        self.fs,self.plan,self.nonce=fs,plan,nonce;self.mutex=threading.RLock();self.sequence=0;self.previous='0'*64;self.lock_fd=None
        def began():
            if state is not None:state.begun=True;state.uncertain=False
        try:
            if state is not None:state.uncertain=True
            try:fs.mkdir_new(ROOT,0,IPC,0o750,created=began)
            except (Stop,FileExistsError,FileNotFoundError,PermissionError,NotADirectoryError):
                if state is not None:state.uncertain=False
                raise
            fs.mkdir_new(PRIVATE,0,0,0o700)
            with fs.directory(PRIVATE) as parent:
                self.lock_fd=os.open('lock',os.O_RDWR|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW|os.O_CLOEXEC,0o600,dir_fd=parent)
                os.fchown(self.lock_fd,0,0);os.fchmod(self.lock_fd,0o600);fcntl.flock(self.lock_fd,fcntl.LOCK_EX|fcntl.LOCK_NB);os.fsync(self.lock_fd);os.fsync(parent)
            fs.atomic_new(PRIVATE+'/snapshot.json',canonical(snapshot))
            fs.atomic_new(PRIVATE+'/recovery-plan.json',canonical(plan))
            worker_plan={'schema':'loopn.scope-a-worker-recovery.v1','nonce':nonce,'artifact_sha256':plan['artifact_sha256'],
                'recovery_plan_sha256':digest(canonical(plan)),'snapshot_sha256':digest(canonical(snapshot)),'receipt_sha256':snapshot['receipt_sha256']}
            fs.atomic_new(ROOT+'/worker-plan.json',canonical(worker_plan),0,IPC,0o440)
            fs.atomic_new(ROOT+'/worker.py',raw_script,0,IPC,0o440)
            self.event('ATTEMPT_INTENT',{'snapshot_sha256':digest(canonical(snapshot)),'receipt_sha256':snapshot['receipt_sha256']})
        except BaseException:self.close();raise
    def event(self,kind,data):
        need(kind in (*PHASES,'ATTEMPT_INTENT','SERVICE_START_INTENT','SERVICE_RETURN','CLEANUP_RESULT','POSTFLIGHT','COMPLETION_INTENT','PRIMARY_FAILURE'),'JOURNAL_EVENT_KIND')
        with self.mutex:
            row={'schema':'loopn.scope-a-recovery-event.v1','seq':self.sequence+1,'previous':self.previous,'kind':kind,'data':data}
            raw=canonical(row);need(len(raw)<=32768,'JOURNAL_EVENT_BOUND')
            self.fs.atomic_new(PRIVATE+'/event-'+format(self.sequence+1,'04d')+'.json',raw)
            self.sequence+=1;self.previous=digest(raw)
            return self.previous
    def complete(self,postflight,broker,stop_proof):
        need(broker.completed and broker.image_id==IMAGE_ID and stop_proof is True,'R99_COMPLETE_EVIDENCE')
        self.fs.atomic_new(PRIVATE+'/postflight.json',canonical(postflight))
        self.event('POSTFLIGHT',{'snapshot_sha256':digest(canonical(postflight))})
        self.event('COMPLETION_INTENT',{'native_execution_enabled':False})
        value={'schema':'loopn.scope-a-recovery-completion.v1','scope':'A_IMAGE_RECOVERY_ONLY',
            'original_receipt_sha256':postflight['receipt_sha256'],'recovery_plan_sha256':digest(canonical(self.plan)),
            'artifact_sha256':self.plan['artifact_sha256'],'snapshot_sha256':digest(self.fs.read(PRIVATE+'/snapshot.json')[0]),
            'postflight_sha256':digest(canonical(postflight)),'event_count':self.sequence,'event_head':self.previous,
            'nonce':self.nonce,'image_id':IMAGE_ID,'pull_invocations':1,'image_inspect_invocations':1,
            'owned_stop_verified':True,'original_attempt_rewritten':False,'scope_a_reconciled':True,
            'native_execution_enabled':False,'authentication_started':False,'additional_spend':0,
            'image_revalidation_required_for_native_acceptance':True}
        self.fs.atomic_new(PRIVATE+'/completion.json',canonical(value))
        return value
    def close(self):
        if self.lock_fd is not None:os.close(self.lock_fd);self.lock_fd=None


def frame_receive(connection,limit=2048):
    raw=bytearray()
    while not raw.endswith(b'\n'):
        block=connection.recv(min(512,limit+1-len(raw)));need(block,'BROKER_FRAME_EOF');raw.extend(block)
        need(len(raw)<=limit and raw.count(b'\n')<=1,'BROKER_FRAME_BOUND')
    return decode(raw,'BROKER_FRAME_JSON')


def owned_unit(row,nonce, *, live=False):
    need(row.get('LoadState')=='loaded' and row.get('Transient')=='yes' and row.get('Description')=='Loopn M2 Scope A image '+nonce
        and row.get('User')=='loopn-worker' and row.get('Group')=='loopn-worker' and not row.get('DropInPaths')
        and row.get('ControlGroup')=='/system.slice/'+UNIT,'I50_UNIT_OWNERSHIP_UNCONFIRMED')
    expected={'Restart':'no','KillMode':'control-group','Delegate':'no','TasksMax':'512','MemoryMax':str(1536*1024**2),'SendSIGKILL':'yes',
        'Type':'exec','SupplementaryGroups':'loopn-m2-ipc','WorkingDirectory':HOME,'UMask':'0077'}
    need(all(row.get(k)==v for k,v in expected.items()),'I50_UNIT_RECIPE_DIFFERS')
    for key,seconds in (('CPUQuotaPerSecUSec',2),('RuntimeMaxUSec',220),('TimeoutStopUSec',5)):
        need(timespan(row.get(key,''))==seconds*1000000,'I50_UNIT_RECIPE_DIFFERS')
    if live:need(row.get('ActiveState')=='active','I10_SERVICE_NOT_ACTIVE')
    return True


def timespan(value):
    """Strict integer systemd show durations, normalized to microseconds."""
    scale={'us':1,'ms':1000,'s':1000000,'min':60000000,'h':3600000000}
    words=value.split();total=0
    need(words and len(words)<=4,'I50_UNIT_DURATION_UNAVAILABLE')
    for word in words:
        match=re.fullmatch(r'([0-9]+)(us|ms|s|min|h)',word)
        need(match is not None,'I50_UNIT_DURATION_UNAVAILABLE');total+=int(match[1])*scale[match[2]]
    return total


class Broker:
    """A live root + peer/cgroup gate consumes every fixed worker step once."""
    def __init__(self,fs,host,journal,nonce,live):
        self.fs,self.host,self.journal,self.nonce,self.live=fs,host,journal,nonce,live
        self.index=0;self.pid=None;self.completed=False;self.image_id=None;self.failure=None;self.owned_seen=False
        self.closed=threading.Event();self.socket=socket.socket(socket.AF_UNIX,socket.SOCK_STREAM)
        try:
            with fs.directory(ROOT) as fd:
                self.socket.bind('/proc/self/fd/'+str(fd)+'/approval.sock')
                os.chown('approval.sock',0,IPC,dir_fd=fd,follow_symlinks=False)
                os.chmod('approval.sock',0o660,dir_fd=fd,follow_symlinks=False)
                self.socket_identity=fs.socket_record(ROOT+'/approval.sock')
            self.socket.listen(2);self.socket.settimeout(.1);self.started=time.clock_gettime(time.CLOCK_BOOTTIME)
            self.thread=threading.Thread(target=self.serve,daemon=True)
        except BaseException:self.socket.close();raise
    def start(self):self.thread.start()
    def verify_peer(self,pid,uid,gid):
        need(uid==gid==WORKER and (self.pid is None or pid==self.pid),'BROKER_WORKER_PEER')
        row=self.host.unit(UNIT);owned_unit(row,self.nonce,live=True)
        need(row.get('MainPID')==str(pid),'BROKER_MAIN_PROCESS')
        need(self.fs.kernel('/proc/'+str(pid)+'/cgroup').strip()==('0::/system.slice/'+UNIT).encode(),'BROKER_PROCESS_CGROUP')
        self.pid=pid;self.owned_seen=True
    def accept_request(self,request,pid,uid,gid):
        need(self.live() and time.clock_gettime(time.CLOCK_BOOTTIME)-self.started<235,'BROKER_LIVE_APPROVAL')
        need(self.fs.socket_record(ROOT+'/approval.sock')==self.socket_identity,'BROKER_SOCKET_REPLACED')
        self.verify_peer(pid,uid,gid)
        need(type(request) is dict and set(request)=={'schema','nonce','seq','phase','ok','code','hints','image_id','reason'},'BROKER_REQUEST_SCHEMA')
        need(request['schema']=='loopn.scope-a-worker-event.v1' and request['nonce']==self.nonce,'BROKER_ATTEMPT_BINDING')
        need(self.index<len(PHASES) and type(request['seq']) is int and request['seq']==self.index+1 and request['phase']==PHASES[self.index],'BROKER_EVENT_ORDER')
        need(type(request['ok']) is bool and (request['code'] is None or type(request['code']) is int and -255<=request['code']<=255),'BROKER_STATUS_SCHEMA')
        need(request['reason'] in ('NONE','IDENTITY','CUSTODY_OR_PIN','SPAWN_ERROR','TIMEOUT','OUTPUT_LIMIT','EXIT_NONZERO','IMAGE_MISMATCH','UNKNOWN'),'BROKER_REASON_SCHEMA')
        need(type(request['hints']) is list and len(request['hints'])<=4 and all(v in ('NAMESPACE_OR_MAPPING','STORAGE_OR_PERMISSION','RATE_LIMIT','NETWORK_OR_TLS') for v in request['hints']),'BROKER_HINT_SCHEMA')
        need(request['image_id'] is None or is_sha(request['image_id']),'BROKER_IMAGE_SCHEMA')
        if request['ok']:
            need(request['reason']=='NONE','BROKER_SUCCESS_REASON')
            if request['phase'] not in ('I31_PULL_EXIT','I41_INSPECT_EXIT'):need(request['code'] is None,'BROKER_UNEXPECTED_EXIT_CODE')
            if request['phase']!='I42_IMAGE_ID':need(request['image_id'] is None,'BROKER_UNEXPECTED_IMAGE_ID')
        self.journal.event(request['phase'],{k:request[k] for k in ('ok','code','hints','image_id','reason')})
        if not request['ok']:
            failure=Stop(request['phase'],'WORKER_STAGE_FAILED')
            failure.worker_evidence={k:request[k] for k in ('phase','code','hints','reason')}
            raise failure
        if request['phase'] in ('I31_PULL_EXIT','I41_INSPECT_EXIT'):need(request['code']==0,request['phase'],'NONZERO_EXIT')
        if request['phase']=='I42_IMAGE_ID':need(request['image_id']==IMAGE_ID,'I42_IMAGE_ID','EXACT_IMAGE_ID_DIFFERS');self.image_id=request['image_id']
        self.index+=1;self.completed=self.index==len(PHASES)
        return {'allow':True}
    def serve(self):
        while not self.closed.is_set():
            try:connection,_=self.socket.accept()
            except socket.timeout:continue
            except OSError:
                if not self.closed.is_set():self.failure=Stop('BROKER_LISTENER_UNAVAILABLE')
                break
            try:
                with connection:
                    connection.settimeout(2)
                    pid,uid,gid=struct.unpack('3i',connection.getsockopt(socket.SOL_SOCKET,socket.SO_PEERCRED,struct.calcsize('3i')))
                    reply=self.accept_request(frame_receive(connection),pid,uid,gid);connection.sendall(canonical(reply)+b'\n')
            except (Stop,OSError,ValueError,TypeError,KeyError) as error:
                self.failure=error if isinstance(error,Stop) else Stop('BROKER_UNAVAILABLE')
                self.closed.set()
    def close(self):
        self.closed.set();self.socket.close()
        if self.thread.is_alive():self.thread.join(timeout=3)
        need(not self.thread.is_alive(),'I51_BROKER_STOP_UNCONFIRMED')


def worker_request(nonce,seq,phase, *, ok=True,code=None,labels=None,image_id=None,reason='NONE'):
    value={'schema':'loopn.scope-a-worker-event.v1','nonce':nonce,'seq':seq,'phase':phase,
        'ok':ok,'code':code,'hints':labels or [],'image_id':image_id,'reason':reason}
    with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as connection:
        connection.settimeout(3);connection.connect(ROOT+'/approval.sock');connection.sendall(canonical(value)+b'\n')
        need(frame_receive(connection)=={'allow':True},phase,'LIVE_APPROVAL_DENIED')


def worker_reason(error):
    if isinstance(error,Stop):
        if error.reason=='TIMEOUT':return 'TIMEOUT'
        if error.reason=='OUTPUT_LIMIT':return 'OUTPUT_LIMIT'
        return 'CUSTODY_OR_PIN'
    return 'SPAWN_ERROR' if isinstance(error,OSError) else 'UNKNOWN'


def worker_main(nonce,fs=None,host=None):
    fs=fs or FS();host=host or Host(fs);seq=0;phase='I20_IDENTITY'
    def emit(name,**kwargs):
        nonlocal seq,phase
        phase=name;seq+=1;worker_request(nonce,seq,name,**kwargs)
    try:
        need(os.getresuid()==(WORKER,)*3 and os.getresgid()==(WORKER,)*3 and set(os.getgroups())-{WORKER}=={IPC},'I20_IDENTITY')
        raw,record=fs.read(ROOT+'/worker-plan.json',32768,exact_mode=0o440);plan=decode(raw)
        need((record['uid'],record['gid'])==(0,IPC) and type(plan) is dict and set(plan)=={'schema','nonce','artifact_sha256','recovery_plan_sha256','snapshot_sha256','receipt_sha256'}
            and plan['schema']=='loopn.scope-a-worker-recovery.v1' and plan['nonce']==nonce and all(is_sha(plan[k]) for k in ('artifact_sha256','recovery_plan_sha256','snapshot_sha256','receipt_sha256')),'I20_PLAN')
        _,artifact=fs.read(ROOT+'/worker.py',1024*1024,exact_mode=0o440)
        need(artifact['sha256']==plan['artifact_sha256'] and (artifact['uid'],artifact['gid'])==(0,IPC),'I20_ARTIFACT')
        emit('I20_IDENTITY')
        phase='I21_POLICY';verifier=Verifier(fs,host)
        for path,expected in CONTRACT['receipt_file_catalogue'].items():
            if path.startswith('/opt/loopn/'):verifier.file(path,expected)
        verifier.source_set();raw,_=fs.read(CONFIG_FILES[0],32768,exact_mode=0o440);pins=decode(raw)
        binding,_,_,_,process=host.components(pins)
        emit('I21_POLICY')
        phase='I22_CONFIGURATION'
        need(fs.entries(HOME+'/.loopn-policy')==['containers.conf','storage.conf'],'I22_CONFIGURATION')
        for path,expected in ((CONFIG_FILES[2],process.configuration['containers.conf']),(CONFIG_FILES[3],process.configuration['storage.conf'])):
            raw,row=fs.read(path,8192,exact_mode=0o600);need(raw==expected and row['uid']==row['gid']==WORKER,'I22_CONFIGURATION')
        emit('I22_CONFIGURATION')
        phase='I23_HELPERS';verifier.generated(True);emit('I23_HELPERS')
        emit('I30_PULL') # root consumes the only pull permission before spawn
        phase='I31_PULL_EXIT'
        value=capture(('/usr/bin/podman','--remote=false','--log-level=error','--events-backend=none','pull','--platform=linux/amd64',IMAGE),
            seconds=180,stdout_limit=65536,stderr_limit=65536,env=process.environment,cwd=HOME)
        emit('I31_PULL_EXIT',ok=value['code']==0,code=value['code'],labels=value['stderr_hints'],reason='NONE' if value['code']==0 else 'EXIT_NONZERO')
        emit('I40_INSPECT')
        phase='I41_INSPECT_EXIT'
        value=capture(('/usr/bin/podman','--remote=false','--log-level=error','--events-backend=none','image','inspect','--format','{{.Id}}',IMAGE),
            seconds=10,stdout_limit=65536,stderr_limit=65536,env=process.environment,cwd=HOME)
        emit('I41_INSPECT_EXIT',ok=value['code']==0,code=value['code'],labels=value['stderr_hints'],reason='NONE' if value['code']==0 else 'EXIT_NONZERO')
        observed=value['stdout'].strip();emit('I42_IMAGE_ID',ok=observed==IMAGE_ID.encode(),image_id=IMAGE_ID if observed==IMAGE_ID.encode() else None,reason='NONE' if observed==IMAGE_ID.encode() else 'IMAGE_MISMATCH')
        emit('I43_DONE');print(canonical({'image_id':IMAGE_ID,'container_executed':False}).decode());return 0
    except (Exception,KeyboardInterrupt) as error:
        try:
            if seq<len(PHASES) and PHASES[seq]==phase:worker_request(nonce,seq+1,phase,ok=False,reason=worker_reason(error))
        except Exception:pass
        print('Scope A image worker stopped; retain the sanitized supervising result.',file=sys.stderr);return 2


def image_arguments(nonce):
    return ('/usr/bin/systemd-run','--unit='+UNIT,'--quiet','--wait','--pipe','--collect','--no-ask-password',
        '--expand-environment=no','--description=Loopn M2 Scope A image '+nonce,'--property=Type=exec',
        '--property=User=loopn-worker','--property=Group=loopn-worker','--property=SupplementaryGroups=loopn-m2-ipc',
        '--property=WorkingDirectory='+HOME,'--property=UMask=0077','--property=Restart=no','--property=RuntimeMaxSec=220',
        '--property=TimeoutStopSec=5','--property=KillMode=control-group','--property=SendSIGKILL=yes','--property=Delegate=no',
        '--property=TasksMax=512','--property=MemoryMax=1536M','--property=CPUQuota=200%',
        '--setenv=PATH=/usr/bin:/bin','--setenv=HOME='+HOME,'--setenv=LANG=C.UTF-8',
        '/usr/bin/python3','-B','-I','-S',ROOT+'/worker.py','--worker',nonce)


def cleanup_owned(fs,host,nonce,owned_seen):
    row=host.unit(UNIT)
    if row.get('LoadState')!='not-found':
        owned_unit(row,nonce)
        if row.get('ActiveState') not in ('inactive','failed'):
            result=host.command(('/usr/bin/systemctl','stop',UNIT),seconds=12,limit=8192)
            need(result['code']==0,'I50_STOP_COMMAND_FAILED');row=host.unit(UNIT)
            if row.get('LoadState')!='not-found':
                owned_unit(row,nonce);need(row.get('ActiveState') in ('inactive','failed'),'I50_STOP_UNCONFIRMED')
    if fs.exists(CGROUP):empty_cgroup(fs.kernel(CGROUP+'/cgroup.events'),'I50_CGROUP_STILL_POPULATED')
    return owned_seen is True


def empty_cgroup(raw,check_id):
    pairs=[line.split() for line in raw.splitlines()]
    need(all(len(p)==2 for p in pairs) and len({p[0] for p in pairs})==len(pairs),'CGROUP_EVENT_SCHEMA')
    need(dict(pairs).get(b'populated')==b'0',check_id)


class Terminal:
    def __init__(self):
        need(os.getresuid()==(0,0,0),'R10_ROOT_REQUIRED');self.fd=os.open('/dev/tty',os.O_RDWR|os.O_NOCTTY|os.O_CLOEXEC)
        try:need(self.live(),'R10_FOREGROUND_TERMINAL_REQUIRED')
        except BaseException:os.close(self.fd);raise
    def live(self):
        try:return os.isatty(self.fd) and os.tcgetpgrp(self.fd)==os.getpgrp()
        except OSError:return False
    def confirm(self,plan_sha,snapshot_sha,receipt_sha):
        challenge=digest(canonical({'recovery_plan':plan_sha,'snapshot':snapshot_sha,'receipt':receipt_sha}))
        text=challenge+' RECOVER_SCOPE_A_IMAGE_ONCE'
        os.write(self.fd,('Verified receipt '+receipt_sha+'\nFrozen recovery plan '+plan_sha+'\nVerified snapshot '+snapshot_sha+
            '\nAuthorize exactly one finite image recovery. Type:\n'+text+'\n> ').encode())
        need(select.select([self.fd],[],[],60)[0] and os.read(self.fd,256).decode('ascii','strict').strip()==text and self.live(),'R10_EXACT_CONFIRMATION_REQUIRED')
    def close(self):os.close(self.fd)


def read_plan(path,expected,owner,fs=None):
    fs=fs or FS();need(is_sha(expected),'R00_EXACT_PLAN_SHA_REQUIRED')
    raw,_=fs.read(str(Path(path).parent/'Loopn_Scope_A_Recovery_Plan.json'),65536,owners={0,owner})
    need(digest(raw)==expected,'R00_RECOVERY_PLAN_DIGEST');plan=decode(raw)
    need(raw==canonical(plan),'R00_NONCANONICAL_PLAN')
    keys={'schema','scope','artifact_sha256','approved_design_sha256','original_plan_sha256','original_source_digest','additional_spend'}
    need(type(plan) is dict and set(plan)==keys and plan['schema']=='loopn.scope-a-recovery-plan.v1' and plan['scope']=='A_IMAGE_RECOVERY_ONLY'
        and plan['approved_design_sha256']=='54ea61156817937f54f1492320f41315de88dadccbc42e2a2609439b3d89586b'
        and plan['original_plan_sha256']==CONTRACT['plan_sha256'] and plan['original_source_digest']==CONTRACT['source_digest']
        and type(plan['additional_spend']) is int and plan['additional_spend']==0,'R00_EXACT_SCOPE')
    script,_=fs.read(str(path),1024*1024,owners={0,owner})
    need(digest(script)==plan['artifact_sha256'],'R00_ARTIFACT_DIGEST');return plan,script


def run_recovery(fs,host,plan,raw_script,terminal, *, checks_out=None,state=None):
    state=state or MutationState()
    verifier=Verifier(fs,host)
    if checks_out is not None:checks_out.append(verifier.checks)
    snapshot=verifier.verify();nonce=secrets.token_hex(16)
    # Nonce participates in the snapshot approval and is never a reusable permit.
    snapshot['recovery_nonce']=nonce
    terminal.confirm(digest(canonical(plan)),digest(canonical(snapshot)),snapshot['receipt_sha256'])
    recheck=Verifier(fs,host)
    if checks_out is not None:checks_out.append(recheck.checks)
    current=recheck.verify();current['recovery_nonce']=nonce
    need(current==snapshot and terminal.live(),'R10_SNAPSHOT_CHANGED_AFTER_CONFIRMATION')
    journal=None;broker=None;broker_closed=False;primary=None;cleanup=None;completion=None
    try:
        journal=Journal(fs,plan,raw_script,snapshot,nonce,state)
        broker=Broker(fs,host,journal,nonce,terminal.live);broker.start()
        journal.event('SERVICE_START_INTENT',{'nonce':nonce,'pull_budget':1})
        try:
            need(terminal.live(),'R10_FOREGROUND_SESSION_LOST')
            result=capture(image_arguments(nonce),seconds=235,stdout_limit=4096,stderr_limit=65536,
                live=lambda:terminal.live() and broker.failure is None)
            if broker.failure is not None:raise broker.failure
            journal.event('SERVICE_RETURN',{'code':result['code'],'hints':result['stderr_hints']})
            if result['code']!=0:
                failure=Stop('I10_SYSTEMD_START_OR_EARLY_EXIT','START_OR_EXIT_UNDETERMINED')
                failure.worker_evidence={'phase':'I10_SYSTEMD_START_OR_EARLY_EXIT','code':result['code'],'hints':result['stderr_hints'],'reason':'START_OR_EXIT_UNDETERMINED'}
                raise failure
            need(broker.completed and broker.image_id==IMAGE_ID and decode(result['stdout'])=={'image_id':IMAGE_ID,'container_executed':False},'I42_ROOT_IMAGE_EVIDENCE')
        except (Exception,KeyboardInterrupt) as error:
            primary=broker.failure or (error if isinstance(error,Stop) else Stop('I10_SERVICE_OPERATION_UNAVAILABLE'))
        try:
            cleanup=cleanup_owned(fs,host,nonce,broker.owned_seen)
            broker.close();broker_closed=True
            journal.event('CLEANUP_RESULT',{'owned_stop_verified':cleanup})
        except Exception as error:
            cleanup=error if isinstance(error,Stop) else Stop('I50_CLEANUP_UNAVAILABLE')
            journal.event('CLEANUP_RESULT',{'owned_stop_verified':False,'check_id':cleanup.check_id})
        if primary is None and broker.failure is not None:primary=broker.failure
        if primary is not None:
            journal.event('PRIMARY_FAILURE',{'check_id':primary.check_id,'reason':primary.reason})
            primary.cleanup_check=cleanup.check_id if isinstance(cleanup,Stop) else None;raise primary
        if isinstance(cleanup,Stop):raise cleanup
        need(cleanup is True,'I50_OWNED_STOP_NOT_ESTABLISHED')
        post_verifier=Verifier(fs,host)
        if checks_out is not None:checks_out.append(post_verifier.checks)
        postflight=post_verifier.verify(postflight=True)
        need(postflight['receipt_record']==snapshot['receipt_record'] and postflight['files']==snapshot['files']
            and postflight['directories']==snapshot['directories'] and postflight['generated']==snapshot['generated']
            and postflight['identities']==snapshot['identities'] and postflight['prerequisites']==snapshot['prerequisites'],'R90_ORIGINAL_STATE_CHANGED')
        completion=journal.complete(postflight,broker,cleanup)
        state.sealed=True
        read_completion(fs,host,plan,raw_script,current_verification=False)
        state.completed=True
        return completion
    finally:
        if broker is not None and not broker_closed:
            try:broker.close()
            except Exception:pass # an earlier operation/cleanup failure remains primary
        if journal is not None:journal.close()


def read_completion(fs,host,plan,raw_script, *, current_verification=True):
    """Acceptance precheck only. Never turns original PARTIAL into completion.

    No Podman, service activation, native permit or credential/session is used.
    Native acceptance must separately revalidate the local image when approved.
    """
    def private_json(name):
        raw,row=fs.read(PRIVATE+'/'+name,4*1024*1024,exact_mode=0o600)
        need((row['uid'],row['gid'])==(0,0),'CHAIN_PRIVATE_CUSTODY');return decode(raw),raw
    need(fs.record_dir(ROOT)['uid']==0 and fs.record_dir(ROOT)['gid']==IPC and fs.record_dir(ROOT)['mode']==0o750,'CHAIN_ROOT_DIRECTORY')
    private=fs.record_dir(PRIVATE);need((private['uid'],private['gid'],private['mode'])==(0,0,0o700),'CHAIN_PRIVATE_DIRECTORY')
    complete,complete_raw=private_json('completion.json');base,base_raw=fs.read(BASE_RECEIPT,256*1024,exact_mode=0o600)
    keys={'schema','scope','original_receipt_sha256','recovery_plan_sha256','artifact_sha256','snapshot_sha256','postflight_sha256',
        'event_count','event_head','nonce','image_id','pull_invocations','image_inspect_invocations','owned_stop_verified',
        'original_attempt_rewritten','scope_a_reconciled','native_execution_enabled','authentication_started','additional_spend',
        'image_revalidation_required_for_native_acceptance'}
    need(type(complete) is dict and set(complete)==keys and type(complete['nonce']) is str and re.fullmatch('[0-9a-f]{32}',complete['nonce']) is not None,'CHAIN_COMPLETION_SCHEMA')
    validate_receipt(decode(base));need(base_raw['sha256']==complete.get('original_receipt_sha256'),'CHAIN_ORIGINAL_RECEIPT_CHANGED')
    stored,stored_raw=private_json('recovery-plan.json');initial,initial_raw=private_json('snapshot.json');post,post_raw=private_json('postflight.json')
    need(stored==plan and digest(raw_script)==plan['artifact_sha256'] and complete['artifact_sha256']==plan['artifact_sha256']
        and complete.get('recovery_plan_sha256')==digest(canonical(plan)),'CHAIN_PLAN_CHANGED')
    need(complete.get('schema')=='loopn.scope-a-recovery-completion.v1' and complete.get('scope')=='A_IMAGE_RECOVERY_ONLY'
        and complete.get('image_id')==IMAGE_ID and complete.get('pull_invocations')==1 and type(complete['pull_invocations']) is int
        and type(complete.get('image_inspect_invocations')) is int and complete['image_inspect_invocations']==1 and complete.get('owned_stop_verified') is True
        and complete.get('original_attempt_rewritten') is False and complete.get('scope_a_reconciled') is True
        and complete.get('native_execution_enabled') is False and complete.get('authentication_started') is False
        and type(complete.get('additional_spend')) is int and complete['additional_spend']==0 and complete.get('image_revalidation_required_for_native_acceptance') is True,'CHAIN_COMPLETION_SCOPE')
    need(complete.get('snapshot_sha256')==digest(initial_raw) and complete.get('postflight_sha256')==digest(post_raw)
        and initial.get('receipt_sha256')==post.get('receipt_sha256')==base_raw['sha256'],'CHAIN_SNAPSHOT_BINDING')
    need(initial.get('recovery_nonce')==complete['nonce'] and initial.get('receipt_record')==post.get('receipt_record')==base_raw
        and all(initial.get(k)==post.get(k) for k in ('files','directories','generated','identities','units','quiescence','later_scope','prerequisites')),'CHAIN_ORIGINAL_SNAPSHOT_CHANGED')
    _,artifact=fs.read(ROOT+'/worker.py',1024*1024,exact_mode=0o440)
    need(artifact['sha256']==plan['artifact_sha256'] and (artifact['uid'],artifact['gid'])==(0,IPC),'CHAIN_WORKER_ARTIFACT')
    worker_raw,worker_row=fs.read(ROOT+'/worker-plan.json',32768,exact_mode=0o440)
    need((worker_row['uid'],worker_row['gid'])==(0,IPC) and decode(worker_raw)=={
        'schema':'loopn.scope-a-worker-recovery.v1','nonce':complete['nonce'],'artifact_sha256':plan['artifact_sha256'],
        'recovery_plan_sha256':digest(canonical(plan)),'snapshot_sha256':digest(initial_raw),'receipt_sha256':base_raw['sha256']},'CHAIN_WORKER_PLAN')
    _,lock_row=fs.read(PRIVATE+'/lock',0,exact_mode=0o600)
    need((lock_row['uid'],lock_row['gid'])==(0,0),'CHAIN_LOCK_CUSTODY');fs.socket_record(ROOT+'/approval.sock')
    count=complete.get('event_count');need(type(count) is int and 1<=count<=64,'CHAIN_EVENT_COUNT')
    expected_names={'snapshot.json','postflight.json','recovery-plan.json','completion.json','lock'}|{'event-'+format(i,'04d')+'.json' for i in range(1,count+1)}
    need(set(fs.entries(PRIVATE))==expected_names,'CHAIN_UNKNOWN_OR_INTERRUPTED_RECORD')
    need(set(fs.entries(ROOT))=={'private','worker.py','worker-plan.json','approval.sock'},'CHAIN_UNKNOWN_ROOT_ENTRY')
    previous='0'*64;events=[]
    for i in range(1,count+1):
        row,raw=private_json('event-'+format(i,'04d')+'.json')
        need(type(row) is dict and set(row)=={'schema','seq','previous','kind','data'} and row['schema']=='loopn.scope-a-recovery-event.v1'
            and type(row['seq']) is int and row['seq']==i and row['previous']==previous,'CHAIN_EVENT_LINK')
        previous=digest(raw);events.append(row)
    need(previous==complete.get('event_head'),'CHAIN_EVENT_HEAD')
    kinds=[e['kind'] for e in events]
    need(kinds==['ATTEMPT_INTENT','SERVICE_START_INTENT',*PHASES,'SERVICE_RETURN','CLEANUP_RESULT','POSTFLIGHT','COMPLETION_INTENT'],'CHAIN_EVENT_ORDER')
    for row in events:
        if row['kind'] in PHASES:
            data=row['data'];need(type(data) is dict and set(data)=={'ok','code','hints','image_id','reason'}
                and data['ok'] is True and data['reason']=='NONE' and type(data['hints']) is list
                and all(v in ('NAMESPACE_OR_MAPPING','STORAGE_OR_PERMISSION','RATE_LIMIT','NETWORK_OR_TLS') for v in data['hints'])
                and len(data['hints'])<=4,'CHAIN_WORKER_STEP_FAILED')
            need((data['code'] is None if row['kind'] not in ('I31_PULL_EXIT','I41_INSPECT_EXIT') else type(data['code']) is int and data['code']==0),'CHAIN_WORKER_EXIT')
            need(data['image_id']==(IMAGE_ID if row['kind']=='I42_IMAGE_ID' else None),'CHAIN_WORKER_IMAGE_FIELD')
    need(events[0]['data']=={'snapshot_sha256':digest(initial_raw),'receipt_sha256':base_raw['sha256']}
        and events[1]['data']=={'nonce':complete['nonce'],'pull_budget':1}
        and events[-2]['data']=={'snapshot_sha256':digest(post_raw)} and events[-1]['data']=={'native_execution_enabled':False},'CHAIN_EVENT_SNAPSHOT_BINDING')
    need(events[6]['kind']=='I30_PULL' and next(e for e in events if e['kind']=='I42_IMAGE_ID')['data'].get('image_id')==IMAGE_ID,'CHAIN_IMAGE_EVIDENCE')
    need(next(e for e in events if e['kind']=='SERVICE_RETURN')['data'].get('code')==0
        and next(e for e in events if e['kind']=='CLEANUP_RESULT')['data'].get('owned_stop_verified') is True,'CHAIN_SERVICE_STOP_EVIDENCE')
    if current_verification:
        current=Verifier(fs,host).verify(postflight=True);need(current==post,'CHAIN_CURRENT_STATE_CHANGED')
    return {'schema':'loopn.scope-a-recovery-acceptance-precheck.v1','scope_a_chain_verified':True,
        'original_receipt_status':'PARTIAL','native_execution_enabled':False,'image_revalidation_required_for_native_acceptance':True}


def safe_enum(value):return value if type(value) is str and re.fullmatch('[A-Z][A-Z0-9_]{0,79}',value) else 'SANITIZED_UNKNOWN'


def safe_report(error,checks=None, *, begun=False,completed=False,sealed=False,uncertain=False):
    value={'schema':'loopn.scope-a-recovery-result.v1','status':'SCOPE_A_RECONCILED_NATIVE_DISABLED' if completed else 'MANUAL_REQUIRED',
        'check_id':safe_enum(error.check_id) if isinstance(error,Stop) else 'RECOVERY_STOPPED','reason':safe_enum(observation_reason(error)),
        'recovery_changes_began':begun,'recovery_completed':completed,'completion_record_written':sealed,'original_receipt_written':False,'original_receipt_expected_status':'PARTIAL',
        'recovery_changes_uncertain':uncertain,
        'recovery_state':'COMPLETION_RECORDED_NATIVE_DISABLED' if completed else 'COMPLETION_PRESENT_REQUIRES_REVIEW' if sealed else 'RECOVERY_PARTIAL' if begun else 'RECOVERY_MUTATION_UNCERTAIN' if uncertain else 'NO_RECOVERY_MUTATION_STARTED',
        'native_execution_enabled':False,'authentication_started':False,'hosted_ci_executed':False,'additional_spend':0}
    count=len(checks) if type(checks) is list else int(checks is not None)
    value['stage']='COMPLETION_VERIFICATION' if value['check_id'].startswith('CHAIN_') else 'POSTFLIGHT' if count>=3 else 'IMAGE_STAGE' if value['check_id'].startswith('I') else 'RECOVERY_RECORDS' if begun or uncertain else 'AFTER_CONFIRMATION' if count==2 else 'PREFLIGHT'
    if isinstance(error,Stop):
        for key in ('expected','observed'):
            value[key]={k:v for k,v in getattr(error,key).items() if re.fullmatch('[a-z][a-z0-9_]{0,63}',k) and type(v) is bool}
    else:
        value.update(expected={'observation_available':True},observed={'observation_available':False})
    if checks is not None:
        value['checks']=[]
        collections=checks if type(checks) is list else [checks]
        for index,group in enumerate(collections):
          for row in group.rows:
            public={k:safe_enum(row[k]) for k in ('check_id','status','reason','condition_id') if k in row}
            public['stage']=('PREFLIGHT','AFTER_CONFIRMATION','POSTFLIGHT')[min(index,2)]
            for key in ('expected','observed'):
                if key in row:public[key]={k:v for k,v in row[key].items() if type(k) is str and re.fullmatch('[a-z][a-z0-9_]{0,63}',k) and type(v) is bool}
            value['checks'].append(public)
    if isinstance(error,Stop) and getattr(error,'cleanup_check',None):value['cleanup_check_id']=safe_enum(error.cleanup_check)
    evidence=getattr(error,'worker_evidence',None)
    if type(evidence) is dict:
        code=evidence.get('code')
        value['image_operation']={'phase':safe_enum(evidence.get('phase')),'code':code if type(code) is int and -255<=code<=255 else None,
            'reason':safe_enum(evidence.get('reason')),'hints':[v for v in evidence.get('hints',[])[:4] if v in ('NAMESPACE_OR_MAPPING','STORAGE_OR_PERMISSION','RATE_LIMIT','NETWORK_OR_TLS')]}
    return value


def summary_text(value):
    lines=[value['status']+' '+value['stage']+' '+value['check_id']+' '+value['reason'],value['recovery_state']]
    for row in value.get('checks',[]):
        if row['status']!='PASS':
            lines.append(row['status']+' '+row['stage']+' '+row['check_id']+' '+row.get('condition_id','')+' '+row.get('reason',''))
            for key in ('expected','observed'):
                if row.get(key):lines.append(key+' '+canonical(row[key]).decode())
    if value.get('cleanup_check_id'):lines.append('CLEANUP '+value['cleanup_check_id'])
    if value.get('image_operation'):lines.append('IMAGE '+canonical(value['image_operation']).decode())
    lines.append('No automatic retry. Native execution remains disabled. Share this sanitized pair only.')
    return '\n'.join(lines)+'\n'


def write_result(package,owner,value):
    # Shared output stays separate from all original attempt directories.
    fs=FS();path=str(package/'Loopn_Scope_A_Recovery_Result')
    # Parent belongs to the approving operator; create exclusively by held fd.
    with fs.directory(str(package),owners={0,owner}) as parent:
        os.mkdir('Loopn_Scope_A_Recovery_Result',0o700,dir_fd=parent)
        target=os.open('Loopn_Scope_A_Recovery_Result',os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW|os.O_CLOEXEC,dir_fd=parent)
        try:
            info=os.fstat(target);need(info.st_uid==0 and stat.S_IMODE(info.st_mode)==0o700,'RESULT_DIRECTORY_CUSTODY')
            entry=os.stat('Loopn_Scope_A_Recovery_Result',dir_fd=parent,follow_symlinks=False)
            need((info.st_dev,info.st_ino)==(entry.st_dev,entry.st_ino),'RESULT_DIRECTORY_CHANGED')
            for name,raw in (('report.json',canonical(value)+b'\n'),('summary.txt',summary_text(value).encode())):
                fd=os.open(name,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW|os.O_CLOEXEC,0o600,dir_fd=target)
                try:write_all(fd,raw);os.fchown(fd,owner,-1);os.fchmod(fd,0o600);os.fsync(fd)
                finally:os.close(fd)
            os.fchown(target,owner,-1);os.fsync(target);os.fsync(parent)
        finally:os.close(target)


class Parser(argparse.ArgumentParser):
    def error(self,message):raise Stop('ARGUMENTS','INVALID_ARGUMENTS')


def main(argv=None):
    terminal=None;owner=0;checks=[];state=MutationState();package=None;report_output=False
    try:
        parser=Parser(description='Review-only by default. No laptop recovery is currently authorized.')
        mode=parser.add_mutually_exclusive_group();mode.add_argument('--recover',action='store_true');mode.add_argument('--verify-completion',action='store_true');mode.add_argument('--worker',help=argparse.SUPPRESS)
        parser.add_argument('--reviewed-recovery');args=parser.parse_args(argv)
        if args.worker is not None:
            need(re.fullmatch('[0-9a-f]{32}',args.worker) is not None and not args.reviewed_recovery,'WORKER_ARGUMENTS')
            need(str(Path(__file__).resolve())==ROOT+'/worker.py','WORKER_INSTALLED_PATH');return worker_main(args.worker)
        if not args.recover and not args.verify_completion:
            print(canonical({'status':'REVIEW_ONLY','recovery_started':False,'native_execution_enabled':False}).decode());return 0
        terminal=Terminal();owner=int(os.environ.get('SUDO_UID','0'));need(owner>0 and owner not in (CONTROLLER,WORKER),'ORIGINAL_OPERATOR_REQUIRED')
        path=Path(__file__).resolve();package=path.parent;fs=FS();host=Host(fs)
        plan,script=read_plan(path,args.reviewed_recovery,owner,fs)
        if args.verify_completion:
            value=read_completion(fs,host,plan,script);print(canonical(value).decode());return 0
        need(not fs.exists(str(package/'Loopn_Scope_A_Recovery_Result'),owners={0,owner}),'PRIOR_RESULT_REQUIRES_REVIEW')
        report_output=True
        run_recovery(fs,host,plan,script,terminal,checks_out=checks,state=state)
        value=safe_report(Stop('R99_COMPLETION','COMPLETED'),checks or None,begun=state.begun,completed=state.completed,sealed=state.sealed,uncertain=state.uncertain)
        write_result(package,owner,value);print(canonical(value).decode());return 0
    except (Exception,KeyboardInterrupt) as error:
        value=safe_report(error,checks or None,begun=state.begun,completed=state.completed,sealed=state.sealed,uncertain=state.uncertain)
        if report_output and package is not None and owner>0:
            try:write_result(package,owner,value)
            except Exception:pass
        print(canonical(value).decode(),file=sys.stderr);return 2
    finally:
        if terminal is not None:
            try:terminal.close()
            except OSError:pass


if __name__=='__main__':raise SystemExit(main())
