# Community handbook

[Documentation](INDEX.md) · [中文操作手册](GENERAL_PLATFORM.md)

Choose **English** or **简体中文** in the page header on public topics, the project workbench or the community administration page. Chinese is the initial language. The browser remembers your choice for this site when local storage is available. You can switch while editing a task or previewing a publication. Project names, research materials and contributions stay in the language their authors used. Work through a project with separate accounts for contributors, reviewers and integrators.

## Administrators

1. Follow the [operations guide](OPERATIONS.en.md) to initialize the authority store and issue the first community operator credential. Use HTTPS for remote browsers. On the host, loopback HTTP also supports the browser's credential-generation function.
2. At `/community-admin`, sign in as the community operator. Open **Create a project**, enter a project identifier and the first administrator's name, then create the project. The browser generates the administrator's credential and sends its digest. Copy the credential privately to its recipient before leaving the page. If the response was lost, keep the same page and repeat with the same project and name.
3. The project administrator signs in at `/` with that project identifier and credential. Under **Members and access**, set the admission policy, invite people or review applications. Assign the research roles that the project needs. A community operator credential and a project administrator credential open different workspaces. Backups, restoration and issuing a fresh community operator credential require host access.
4. To share a validator, register its provider, protocol, version, capabilities and capacity in **Service directory**. Grant it to each project using that project's verifier identity and project capacity. Service configuration references point to aliases provisioned on the host. Disabling the service affects every grant. Revoking a project grant affects that project. [Provider setup](INTEGRATIONS.en.md#validation-providers-and-capacity)
5. In the project workbench, open **Topic publication**, select the public records, files and attribution, preview, then confirm. Test the result in a signed-out window at `/topics`. Changing the internal plan does not automatically publish a new public snapshot.
6. Use **Configuration transfer** to export selected organization, templates and requirements. Review free text before transfer. In another initialized project rebind local services and repository slots, preview, then confirm using that preview. Imported public content starts as a private draft. Use a separate backup to preserve the actual research history.

**When a read stalls.** While changing projects, the administrator page clears the old member list and keeps edits disabled until the new project's data arrive. The community and monitor views show a slow-request notice after 2.5 seconds and time out after 15 seconds. Use **Refresh** in the administration view or **Refresh status** in the monitor. The visible first monitor page polls every five seconds.

## Experts and reviewers

1. A lead (`lead`) publishes a task version under **Tasks**. Choose a template or specify required outputs, formats, byte limits, evidence reservation, checks, acceptance criteria and available slots. For an existing task, select its current version as the parent. Each release fixes its inputs and contract.
2. Under **Research map**, propose the question, route, work package or task and explain the change. A lead approves the proposal before it changes the plan. Choose whether a downstream task may take specific files after upstream submission, verification, adoption or merge. A scientific prerequisite refers to a particular research claim. The graph also displays organizational hierarchy.

   On a large graph, enter the node's name or its immediate parent's name in **Find a research node** and select a match. With a single match, press Enter. Repeated titles include the parent and, if still ambiguous, the node key. Inside the graph, use ↑/↓ to select visible nodes, Home/End for the first or last, and Tab to leave. Selecting a search result expands its ancestors and centers it.
3. Open the task for members to claim, or invite a particular member. Acceptance and direct claims consume the same capacity. Use **Research discussion** to record questions, negative results and remaining obstacles.
4. A reviewer (`reviewer`) opens the fixed claim under **Verification and review**. Read every required check, its rule version, covered material, outcome and limitations. For a human-only contract, review the sealed materials directly. Give a reasoned opinion and identify any requested corrections. A failed infrastructure check needs a diagnostic or a new eligible attempt.
5. An integrator (`integrator`) records an adoption decision against the fixed claim and review. Then select adopted sources for synthesis and record unresolved gaps. If a prerequisite or adoption is withdrawn, inspect the current review status before further integration. Earlier signed decisions and research versions remain available. A repository merge and a research adoption have separate records.

## Members

Join through the public topic's participation guide or a private invitation. Keep the credential in a private file on your machine. The public page, project workbench and member client all use the permissions of the relevant project.

1. In the task hall, search by topic or capabilities, check eligibility and read the current revision, prerequisites and acceptance criteria. Claim it or accept your invitation. Keep the attempt's ticket, version and input digests.
2. During the lease, read the inputs released for that attempt and renew before expiry. Report a blockage or return the lease with a reason if you cannot finish. The platform records the limits it manages. Your own computing time and model spending remain under your control.
3. Upload the contract's named files and supply a statement, scientific scope and AI disclosure. A research PR contract also binds the repository and exact commits. Use the result and feedback views to see verification, review and adoption separately.
4. If revision is requested, keep the previous attempt. Claim the current version in a new work directory and link the new submission to the old claim and the reviews it answers. If a write response is lost, preserve the same payload and key to reconcile the operation. [Agent commands and retry](INTEGRATIONS.en.md#agent-and-http-api)

## Evidence and access

Task contracts default to 8 files and 128 KiB of raw material. A general inline or compressed contract may specify up to 32 files and 1 MiB total. Filesystem storage supports up to 128 files and 16 MiB total. Named outputs, per-file limits, the attempt's reserved bytes and project budgets still apply. Transport size is measured on the encoded JSON body. For a worked configuration, use the [64-file, 4 MiB contract](../examples/contracts/material-batch.json) as the task's `contract`.

Export the project from **History and export** with an authorized human credential. An export can contain private material. Preserve it in a location approved for that project. Run the following from an installation or source tree, replacing the filename with your export:

```sh
python3 -m research.exchange research.json
python3 -m research.exchange research.json --replay
```

An independently obtained receipt digest can be passed with `--sha256`. Verify signed reports and decisions with the instance public key obtained through a trusted channel. Replay exit code 2 means the archive passed structural verification but one or more checks could not be replayed. Inspect their individual reasons. Withdrawn files are excluded from new downloads and exports. Existing downloaded copies remain with their recipients. After a restore, follow the [operations guide](OPERATIONS.en.md) to switch authority generation and issue current credentials.
