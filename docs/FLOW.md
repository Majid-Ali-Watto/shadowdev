# How ShadowDev works

[README](../README.md) · [Features](../FEATURES.md) · [Install](../INSTALL.md) · [User guide](USER-GUIDE.md) · [Admin](ADMIN.md) · [Safety](SAFETY.md) · [Architecture](ARCHITECTURE.md)

## The whole picture

From opening it the first time to a merged PR. Every automatic step is a switch per project.

```mermaid
flowchart TD
    subgraph setup ["1 · Set up once, on the page"]
        direction LR
        open["make open<br/><small>a link that works once</small>"] --> acc["Accounts<br/><small>Jira, GitHub, AI, chat:<br/>as many as you use</small>"]
        acc --> proj["Add a project<br/><small>repos, Jira keys, and which<br/>accounts it runs with</small>"]
    end

    setup --> assigned["2 · An issue is assigned to you"]
    assigned --> hook["Jira tells it<br/><small>webhook</small>"] --> queue
    assigned --> poll["It asks Jira<br/><small>every few minutes</small>"] --> queue
    assigned --> hand["You start it<br/><small>Run issues now</small>"] --> queue
    assigned --> slack["You write to<br/>yourself in Slack"] --> queue

    queue["Queue<br/><small>most urgent first; waits while<br/>the AI account is at its limit</small>"]
    run["3 · Run<br/><small>analyse, change, test, review<br/>(next diagram)</small>"]
    pr["4 · PR opened as you<br/><small>ticket to In Review,<br/>reviewers asked</small>"]
    fix["Fixed on the PR's branch<br/><small>tests run again, then pushed</small>"]
    merged(["5 · Your team merges it"])

    queue --> run --> pr
    pr -->|"review comments, failing CI<br/>or merge conflicts"| fix --> pr
    pr -->|approved| merged
```

## Inside one run

```mermaid
flowchart TD
    check{"Assigned to you, and<br/>not handled already?"}
    check -->|no| skipped(["Skipped"])
    check -->|yes| clone["Clone the project's repos<br/><small>ticket to In Progress</small>"]
    clone --> analyse["AI analyses the issue<br/><small>it can only read</small>"]
    analyse --> clear{"Clear enough<br/>to work on?"}
    clear -->|"no"| ask(["Asks the reporter on the ticket, or you<br/><small>it runs again once answered</small>"])
    clear -->|yes| plan["Root cause or plan<br/>written on the ticket"]
    plan --> change["AI changes the code"]
    change --> test{"Tests pass<br/>in the sandbox?"}
    test -->|"no: new failures<br/>go back to the AI"| change
    test -->|"still failing after<br/>the last attempt"| failed(["Failed: nothing is pushed<br/><small>ticket moves back, you can retry</small>"])
    test -->|yes| review["A second AI session reviews the change<br/><small>what it finds is fixed<br/>and tested again</small>"]
    review --> proof["Bugs: the new test is run without the fix<br/><small>it should fail there; the PR<br/>says what it proves</small>"]
    proof --> push["Commit and push as you"]
    push --> hours{"Within your<br/>working hours?"}
    hours -->|"no: waits for them"| pr
    hours -->|yes| pr(["PR opened<br/><small>ticket to In Review,<br/>reviewers asked</small>"])
```

However a run ends, its clones and the AI's transcript are deleted from your computer.

## Where things are

```mermaid
flowchart TD
    subgraph computer ["Your computer"]
        you(["You, in the browser"]) <--> server["ShadowDev server<br/><small>its page opens only<br/>on this computer</small>"]
        server <--> db[("Database<br/><small>accounts, projects, runs;<br/>tokens encrypted</small>")]
        server <--> work["Sandbox: AI session and tests<br/><small>see the run's code, never your<br/>Jira, GitHub or chat tokens</small>"]
    end
    server <--> services["Jira, GitHub, Slack"]
    work <--> ai["Claude or<br/>another AI"]
```

Each project uses the accounts you picked for it, and everything is done as you. Jira, GitHub and Slack stand for whichever issue tracker, code host and chat you connected. Projects can share accounts.
