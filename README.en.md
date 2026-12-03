# AI4SCI Community

[中文](README.md) · [Documentation / 文档索引](docs/INDEX.md)

AI4SCI Community is a self-hosted platform for research communities. Experts define the research questions, deliverables and acceptance criteria. Members work with their own tools or delegated agents. The platform records machine checks, expert reviews, adoption decisions, synthesis and Git merges separately. Each project controls membership and publication.

## How work moves through the system

| Stage | Result |
| --- | --- |
| Plan | Leads publish versioned tasks and approve proposed changes to the research map. The map distinguishes hierarchy, handoff of execution materials and scientific prerequisites. |
| Contribute | Members claim a fixed task revision or accept an assignment. Each lease identifies its owner, input snapshot and expiry. Members can attach files or submit material from a pinned research PR. |
| Validate | Local workers or external services authorized for the project run pinned rules. The controller holds the credential. An offline executor receives only the inputs released for that attempt. |
| Review and publish | Reviewers assess the declared scope and can request revisions. Integrators decide adoption. Administrators preview and select what becomes public. Withdrawing a prerequisite can reopen downstream work for review while preserving earlier decisions. |

The browser, member client and validation controller use an HTTP API. A single host stores research records and authority data in local SQLite databases. Filesystem-backed contracts store larger objects on a private volume. Optional services connect an authorized GitHub repository, Jenkins, GitHub Actions or an independent validation host.

## Start an empty community on your computer

Run these commands from the source directory on Linux with CPython 3.12, SQLite, OpenSSL 3 and libseccomp available. Use a regular account. The commands create a new private directory.

```sh
umask 077
site_dir=$(mktemp -d)
printf '%s\n' "$site_dir"
python3 -m research --state "$site_dir/state" init --community 'Pilot'
python3 -m research --state "$site_dir/state" community-operator operator --ttl 86400 --token-file "$site_dir/operator.token"
python3 -m research --state "$site_dir/state" serve --host 127.0.0.1 --port 8741
```

Open <http://127.0.0.1:8741/community-admin> on the same machine. Sign in with the contents of the private `operator.token` file. Choose **新建项目** (New project) and hand the generated credential to the first project administrator. That administrator signs in at <http://127.0.0.1:8741/> and sets membership and roles under **成员与身份**. Participants follow the project's joining instructions. Public topics appear at <http://127.0.0.1:8741/topics>. Stop the local service with Ctrl-C. Restart it with the same state directory to continue.

## Open source and contributions

The framework, project-authored documentation and included project-authored synthetic examples are available under the [MIT License](LICENSE). You can deploy and run the examples from this source. Member-contributed papers, datasets and domain rules have their own terms. Offline installers and prebuilt images are planned for the formal release.

[Deploy and run an example from source](docs/SOURCE_GUIDE.md) · [Contributing](CONTRIBUTING.md) · [Report a security issue privately](SECURITY.md)

## Install and operate

[Deploy and back up](docs/OPERATIONS.en.md) · [Researcher and member handbook](docs/USER_GUIDE.en.md) · [Agents and services](docs/INTEGRATIONS.en.md)
