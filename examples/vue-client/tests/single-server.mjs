// One server, three users: rooms, messaging features, media, agents with tool
// approval, and the admin console.
import { composerOf, makePng } from "./harness.mjs";

export async function singleServer(s, { eng }) {
  const bob = await s.login(eng, "bob", "Bob Brown");
  const alice = await s.login(eng, "alice", "Alice Anders");
  await s.screenshot(alice, "01-home");

  // A public room, created with an invite.
  await alice.getByRole("button", { name: "Create a room" }).first().click();
  await alice.getByLabel("Name").fill("Platform team");
  await alice.getByLabel("Topic").fill("Builds, deploys and the on-call rota");
  await alice.getByText("Public: anyone").click();
  await alice.getByPlaceholder("Search by name, or enter @user:server").fill("bob");
  await alice.getByRole("button", { name: /Bob Brown/ }).click();
  await alice.getByRole("button", { name: "Create", exact: true }).click();
  await alice.getByRole("heading", { name: "Platform team" }).waitFor();
  const composer = composerOf(alice);
  await composer.fill("Hello team! Deploy is at 3pm.");
  await composer.press("Enter");
  await alice.getByText("Hello team! Deploy is at 3pm.").waitFor();

  // Bob accepts, is seen typing, and answers.
  await bob.getByRole("button", { name: "Accept" }).click();
  await bob.getByRole("heading", { name: "Platform team" }).waitFor();
  await bob.getByText("Hello team! Deploy is at 3pm.").waitFor();
  const bobComposer = composerOf(bob);
  await bobComposer.fill("Sounds good");
  await alice.getByText(/Bob Brown is typing/).waitFor({ timeout: 10000 });
  await bobComposer.press("Enter");
  await alice.getByText("Sounds good").waitFor();

  // Reaction, reply, edit (↑ edits your last message), thread.
  const msg = alice.locator("article", { hasText: "Sounds good" });
  await msg.hover();
  await msg.getByTitle("React").click();
  await msg.getByRole("button", { name: "🎉" }).click();
  await bob.locator("article", { hasText: "Sounds good" }).getByRole("button", { name: /🎉/ }).waitFor();
  await msg.hover();
  await msg.getByTitle("Reply", { exact: true }).click();
  await composer.fill("Thanks Bob");
  await composer.press("Enter");
  await alice.locator("article", { hasText: "Thanks Bob" }).locator(".quote").waitFor();
  await alice.locator("article.pending").first().waitFor({ state: "detached" });
  await composer.press("ArrowUp");
  await composer.fill("Thanks Bob, see you there");
  await composer.press("Enter");
  await bob.getByText("(edited)").waitFor();
  await bob.getByText("Thanks Bob, see you there").waitFor();
  const first = alice.locator("article", { hasText: "Hello team!" });
  await first.hover();
  await first.getByTitle("Reply in thread").click();
  const threadBox = alice.getByPlaceholder("Reply in thread");
  await threadBox.fill("Rollback plan is in the wiki");
  await threadBox.press("Enter");
  await bob.getByRole("button", { name: /1 reply/ }).waitFor();
  await s.screenshot(alice, "02-thread");

  // An image upload, downloaded through the authenticated media API.
  await alice.locator("input[type=file]").first().setInputFiles({ name: "diagram.png", mimeType: "image/png", buffer: makePng(64, 48) });
  await bob.locator("article img[alt='diagram.png']").waitFor({ timeout: 15000 });
  await bob.waitForFunction(() => document.querySelector("article img[alt='diagram.png']")?.naturalWidth === 64);

  // Deleting a message.
  const thanks = alice.locator("article", { hasText: "see you there" });
  await thanks.hover();
  alice.once("dialog", (d) => d.accept());
  await thanks.getByTitle("Delete").click();
  await bob.getByText("Message deleted").waitFor();
  await s.screenshot(bob, "03-room");

  // The member list, room settings and the room menu.
  await alice.getByRole("button", { name: "Members" }).click();
  await alice.locator(".panel .member", { hasText: "@bob:" }).waitFor();
  await alice.getByRole("button", { name: "Room settings" }).click();
  await alice.getByText("Servers in this room").waitFor();
  await alice.getByRole("button", { name: "Roles", exact: true }).click();
  await alice.getByLabel("Ban members").waitFor();
  await s.screenshot(alice, "03b-settings");
  await alice.getByRole("button", { name: "Close", exact: true }).click();
  await alice.locator(".entry", { hasText: "Platform team" }).click({ button: "right" });
  await alice.getByRole("menuitem", { name: "Room settings" }).waitFor();
  await alice.keyboard.press("Escape");
  await alice.getByRole("menu").waitFor({ state: "detached" });

  // A direct chat with the helpdesk agent: a tool call, then one that needs approval.
  await alice.locator("aside a", { hasText: "Helpdesk" }).click();
  await alice.getByRole("heading", { name: "Helpdesk" }).waitFor({ timeout: 15000 });
  await composer.fill("what time is it?");
  await composer.press("Enter");
  await alice.getByText(/It's \d\d:\d\d UTC/).waitFor({ timeout: 20000 });
  await composer.fill("open a ticket: printer on floor 3 is jammed");
  await composer.press("Enter");
  await alice.getByText("Approval needed").waitFor({ timeout: 20000 });
  await s.screenshot(alice, "04-approval");
  await alice.getByRole("button", { name: /Approve/ }).click();
  await alice.getByText(/Opened ticket #\d+/).waitFor({ timeout: 20000 });
  await alice.locator(".approval .badge", { hasText: "approved" }).waitFor();

  // Agents answer in Markdown: shown formatted (here, a table).
  await composer.fill("list tickets");
  await composer.press("Enter");
  const table = alice.locator(".md table").last();
  await table.locator("td", { hasText: "printer on floor 3 is jammed" }).waitFor({ timeout: 20000 });
  await table.locator("th", { hasText: "Ticket" }).waitFor();
  await s.screenshot(alice, "04b-markdown");

  // Agents send files: a CSV with a caption, downloaded like any attachment.
  await composer.fill("export tickets");
  await composer.press("Enter");
  const file = alice.locator("article", { hasText: "Open tickets" }).locator("button.file", { hasText: "tickets.csv" });
  await file.waitFor({ timeout: 20000 });
  await alice.getByText("Sent tickets.csv (1 tickets).").waitFor({ timeout: 20000 });
  const [download] = await Promise.all([alice.waitForEvent("download"), file.click()]);
  const csv = await streamText(await download.createReadStream());
  if (download.suggestedFilename() !== "tickets.csv" || !csv.includes('"printer on floor 3 is jammed"')) {
    throw new Error(`unexpected download ${download.suggestedFilename()}: ${csv}`);
  }
  await s.screenshot(alice, "04c-agent-file");

  // Documents (artifacts): a card in the chat opens the panel beside it.
  await composer.fill("write a ticket report");
  await composer.press("Enter");
  const card = alice.locator(".artifact-card", { hasText: "Ticket report" });
  await card.waitFor({ timeout: 20000 });
  await alice.getByText(/Shared document "Ticket report" \(markdown, id \w+, version 1\)/).waitFor({ timeout: 20000 });
  await card.locator("button.open").click();
  const docPanel = alice.locator(".artifact-panel");
  await docPanel.locator(".md h1", { hasText: "Ticket report" }).waitFor();
  await docPanel.locator(".md li strong", { hasText: "#101" }).waitFor();
  await s.screenshot(alice, "04d-artifact-panel");
  await docPanel.getByRole("button", { name: "Source" }).click();
  await docPanel.locator("pre.plain", { hasText: "# Ticket report" }).waitFor();
  await docPanel.getByRole("button", { name: "Preview" }).click();
  const [doc] = await Promise.all([alice.waitForEvent("download"), docPanel.getByRole("button", { name: "Download" }).click()]);
  const md = await streamText(await doc.createReadStream());
  if (doc.suggestedFilename() !== "ticket-report.md" || !md.startsWith("# Ticket report\n")) {
    throw new Error(`unexpected document download ${doc.suggestedFilename()}: ${md}`);
  }

  // A new version (as a person's edit will send): the panel follows the latest,
  // older versions stay a pick away. Its text is sanitized: no raw HTML, no images.
  await alice.evaluate(async () => {
    const [key, value] = Object.entries(localStorage).find(([k]) => k.startsWith("fcs.session:"));
    const base = key.slice("fcs.session:".length);
    const token = JSON.parse(value).accessToken;
    const roomId = localStorage.getItem("fcs.room");
    const msgs = await fetch(`${base}/_matrix/client/v3/rooms/${encodeURIComponent(roomId)}/messages?dir=b&limit=50`, {
      headers: { Authorization: `Bearer ${token}` },
    }).then((r) => r.json());
    const meta = msgs.chunk.find((e) => e.content?.["fcs.artifact"]).content["fcs.artifact"];
    const send = async (text, artifact, txn) => {
      const up = await fetch(`${base}/_matrix/media/v3/upload?filename=doc`, {
        method: "POST",
        headers: { Authorization: `Bearer ${token}`, "Content-Type": "text/plain" },
        body: text,
      }).then((r) => r.json());
      await fetch(`${base}/_matrix/client/v3/rooms/${encodeURIComponent(roomId)}/send/m.room.message/${txn}`, {
        method: "PUT",
        headers: { Authorization: `Bearer ${token}`, "Content-Type": "application/json" },
        body: JSON.stringify({
          msgtype: "m.file",
          body: artifact.title,
          filename: artifact.kind === "csv" ? "costs.csv" : "ticket-report.md",
          url: up.content_uri,
          info: { mimetype: artifact.kind === "csv" ? "text/csv" : "text/markdown", size: text.length },
          "fcs.artifact": artifact,
        }),
      });
    };
    await send(
      '# Ticket report\n\nAll fixed. <img src=x onerror="window.pwned=1"><script>window.pwned=1</script> ![logo](https://example.org/logo.png)\n',
      { ...meta, version: 2 },
      "doc2",
    );
    await send('item,cost\n"Printer, floor 3",120\n"Toner ""XL""",45\n', { id: "costs1", kind: "csv", title: "Costs", version: 1 }, "csv1");
  });
  await docPanel.locator(".md p", { hasText: "All fixed." }).waitFor({ timeout: 10000 });
  await docPanel.locator("select").locator("option", { hasText: "2 (latest)" }).waitFor({ state: "attached" });
  const docHtml = await docPanel.locator(".md").evaluate((el) => ({
    html: el.innerHTML,
    pwned: window.pwned,
    bad: el.querySelectorAll("script, img, [onerror]").length,
  }));
  if (docHtml.pwned || docHtml.bad || !docHtml.html.includes("&lt;script&gt;")) {
    throw new Error(`unsafe document rendering: ${docHtml.html}`);
  }
  await docPanel.locator("select").selectOption("1");
  await docPanel.getByText("You're looking at an older version.").waitFor();
  await docPanel.locator(".md li strong", { hasText: "#101" }).waitFor();
  await docPanel.getByRole("button", { name: /Show the latest \(version 2\)/ }).click();
  await docPanel.locator(".md p", { hasText: "All fixed." }).waitFor();

  // A CSV document is a table.
  await alice.locator(".artifact-card", { hasText: "Costs" }).locator("button.open").click();
  await docPanel.locator("th", { hasText: "cost" }).waitFor();
  await docPanel.locator("td", { hasText: "Printer, floor 3" }).waitFor();
  await docPanel.locator("td", { hasText: 'Toner "XL"' }).waitFor();
  await s.screenshot(alice, "04e-artifact-csv");
  await docPanel.getByRole("button", { name: "Close document" }).click();
  await docPanel.waitFor({ state: "detached" });

  // Formatted text from the network is sanitized: no scripts, handlers, images,
  // styles or javascript: links, and reply fallbacks are dropped.
  await alice.evaluate(async () => {
    const [key, value] = Object.entries(localStorage).find(([k]) => k.startsWith("fcs.session:"));
    const base = key.slice("fcs.session:".length);
    const headers = { Authorization: `Bearer ${JSON.parse(value).accessToken}`, "Content-Type": "application/json" };
    const created = await fetch(`${base}/_matrix/client/v3/createRoom`, {
      method: "POST",
      headers,
      body: JSON.stringify({ name: "Formatting" }),
    });
    const { room_id } = await created.json();
    await fetch(`${base}/_matrix/client/v3/rooms/${encodeURIComponent(room_id)}/send/m.room.message/fmt1`, {
      method: "PUT",
      headers,
      body: JSON.stringify({
        msgtype: "m.text",
        body: "Release notes",
        format: "org.matrix.custom.html",
        formatted_body:
          '<mx-reply><blockquote>quoted fallback</blockquote></mx-reply><h2 style="color:red" onclick="window.__xss=1">Release notes</h2>' +
          '<img src="x" onerror="window.__xss=2"><script>window.__xss=3</script>' +
          '<p><a href="javascript:window.__xss=4">bad link</a> <a href="https://example.com">good link</a></p>' +
          '<pre><code class="language-python evil">print("hi")</code></pre>',
      }),
    });
  });
  await alice.locator("aside a", { hasText: "Formatting" }).click();
  const rich = alice.locator(".md", { hasText: "Release notes" });
  await rich.locator("h2", { hasText: "Release notes" }).waitFor({ timeout: 15000 });
  const unsafe = await rich.evaluate((el) => ({
    xss: window.__xss,
    tags: el.querySelectorAll("img, script, mx-reply, [style], [onclick], [onerror]").length,
    js: el.querySelectorAll('a[href^="javascript"]').length,
    fallback: el.textContent.includes("quoted fallback"),
    good: el.querySelector('a[href="https://example.com"]')?.getAttribute("rel"),
    code: el.querySelector("pre code")?.className,
  }));
  if (unsafe.xss !== undefined || unsafe.tags || unsafe.js || unsafe.fallback || unsafe.good !== "noopener noreferrer" || unsafe.code !== "language-python") {
    throw new Error(`formatted_body wasn't sanitized: ${JSON.stringify(unsafe)}`);
  }

  // Adding an agent to a group room and @mentioning it: it answers in a thread.
  await alice.locator("aside a", { hasText: "Platform team" }).click();
  if (!(await alice.locator(".panel h3", { hasText: "Members" }).isVisible())) {
    await alice.getByRole("button", { name: "Members" }).click();
  }
  // Through the invite dialog in the room header.
  await alice.getByRole("button", { name: "Invite people" }).first().click();
  await alice.getByRole("dialog").getByRole("button", { name: /Echo/ }).click();
  await alice.getByRole("dialog").getByRole("button", { name: "Invite", exact: true }).click();
  await alice.locator(".panel .member", { hasText: "@echo:" }).waitFor({ timeout: 15000 });
  await composer.fill("@ech");
  await alice.getByRole("option", { name: /Echo/ }).waitFor();
  await composer.press("Tab");
  await composer.pressSequentially("are you there?");
  await composer.press("Enter");
  await alice.locator("article", { hasText: "are you there?" }).getByRole("button", { name: /1 reply/ }).click({ timeout: 20000 });
  await alice.getByText(/You said:/).waitFor({ timeout: 20000 });
  await s.screenshot(alice, "05-agent-thread");

  // Spaces: Alice creates one with a first room, adds an existing room to it, and
  // invites Bob, who joins its rooms without an invite of their own.
  await alice.getByRole("button", { name: "Create a space" }).first().click();
  await alice.getByLabel("Space name").fill("Engineering");
  await alice.getByRole("button", { name: "Create space" }).click();
  await alice.getByRole("heading", { name: "general" }).waitFor({ timeout: 15000 });
  await alice.getByRole("button", { name: "Engineering menu" }).click();
  await alice.getByRole("menuitem", { name: "Add existing rooms" }).click();
  await alice.getByRole("button", { name: "Add Platform team" }).click();
  await alice.getByRole("dialog").getByText("Platform team").first().waitFor();
  await alice.getByRole("button", { name: "Close", exact: true }).click();
  await alice.locator("aside .entry", { hasText: "Platform team" }).waitFor();
  await alice.getByRole("button", { name: "Engineering menu" }).click();
  await alice.getByRole("menuitem", { name: "Invite people" }).click();
  await alice.getByRole("dialog").getByPlaceholder("Search by name, or enter @user:server").fill("bob");
  await alice.getByRole("dialog").getByRole("button", { name: /Bob Brown/ }).click();
  await alice.getByRole("dialog").getByRole("button", { name: "Invite", exact: true }).click();
  // In Home, the space's rooms are gone from the list.
  await alice.getByRole("button", { name: "Home" }).click();
  await alice.locator("aside .entry", { hasText: "Platform team" }).waitFor({ state: "detached" });

  await bob.getByRole("button", { name: "Home" }).click();
  await bob.locator(".invite", { hasText: "Engineering" }).getByRole("button", { name: "Accept" }).click({ timeout: 15000 });
  await bob.getByRole("heading", { name: "Engineering" }).waitFor({ timeout: 15000 });
  await bob.locator("aside .entry", { hasText: "Platform team" }).waitFor();
  await bob.getByRole("button", { name: "Join general" }).click({ timeout: 15000 });
  await bob.getByRole("heading", { name: "general" }).waitFor({ timeout: 15000 });
  await bob.getByText(/let members of Engineering join/).waitFor();
  await s.screenshot(bob, "05b-space");

  // Development sign-in: a temporary user with a random name, no GitLab.
  const ctx = await s.browser.newContext({ viewport: { width: 1400, height: 860 } });
  const temp = await ctx.newPage();
  await temp.goto(eng);
  await temp.getByRole("button", { name: "Continue as a temporary user" }).click();
  await temp.getByText("Rooms", { exact: true }).waitFor({ timeout: 20000 });
  const tempId = await temp.locator(".me-id").innerText();
  if (!/^@dev-[a-z]+-[a-z]+-\d{4}:eng\.localhost$/.test(tempId)) throw new Error(`unexpected temporary user ${tempId}`);
  await temp.getByRole("button", { name: "Create a room" }).first().click();
  await temp.getByLabel("Name").fill("Scratch");
  await temp.getByRole("button", { name: "Create", exact: true }).click();
  await temp.getByRole("heading", { name: "Scratch" }).waitFor();
  await s.screenshot(temp, "05c-temporary-user");
  await ctx.close();

  // Password accounts: sign up from the login page, sign out, sign back in.
  const pwCtx = await s.browser.newContext({ viewport: { width: 1400, height: 860 } });
  const grace = await pwCtx.newPage();
  await grace.goto(eng);
  await grace.getByRole("button", { name: "Create an account" }).click();
  await grace.getByLabel("User name").fill("Grace");
  await grace.getByLabel("Password", { exact: true }).fill("grace password");
  await grace.getByLabel("Confirm password").fill("grace password");
  await grace.getByRole("button", { name: "Create account" }).click();
  await grace.getByText("Rooms", { exact: true }).waitFor({ timeout: 20000 });
  if ((await grace.locator(".me-id").innerText()) !== "@grace:eng.localhost") throw new Error("unexpected user ID");
  await grace.getByRole("button", { name: "Sign out" }).click();
  await grace.getByLabel("User name").fill("grace");
  await grace.getByLabel("Password").fill("not her password");
  await grace.getByRole("button", { name: "Sign in", exact: true }).click();
  await grace.getByText("Invalid user name or password").waitFor();
  await grace.getByLabel("Password").fill("grace password");
  await grace.getByRole("button", { name: "Sign in", exact: true }).click();
  await grace.getByText("Rooms", { exact: true }).waitFor({ timeout: 20000 });
  await pwCtx.close();

  // The admin console.
  const admin = await s.login(eng, "admin", "Chat Admin");
  await admin.getByText("Server admin").click();
  await admin.getByText("active users").waitFor();
  await admin.getByRole("button", { name: "Users", exact: true }).click();
  await admin.getByText("@alice:eng.localhost").first().waitFor();
  await admin.getByRole("button", { name: "Rooms", exact: true }).click();
  await admin.getByText("Platform team").first().waitFor();
  await admin.getByRole("button", { name: "Media", exact: true }).click();
  await admin.getByText("diagram.png").first().waitFor();
  await admin.getByRole("button", { name: "Audit log", exact: true }).click();
  await s.screenshot(admin, "06-admin");
}

async function streamText(stream) {
  const chunks = [];
  for await (const chunk of stream) chunks.push(chunk);
  return Buffer.concat(chunks).toString("utf8");
}
