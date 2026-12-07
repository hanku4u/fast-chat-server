// A phone: the room list is a drawer, panels are full-screen sheets, and the
// conversation gets the whole width. Run with the rest: npm run test:browser.
import assert from "node:assert/strict";
import { composerOf } from "./harness.mjs";

export const PHONE = {
  viewport: { width: 390, height: 844 },
  isMobile: true,
  hasTouch: true,
  deviceScaleFactor: 3,
};

export async function mobile(s, { eng }) {
  const page = await s.login(eng, "alice", "Alice Anders", PHONE);
  const { width, height } = PHONE.viewport;

  /** Nothing may stick out sideways: a phone cannot scroll the page to see it. */
  const noOverflow = async (target, where) => {
    const over = await target.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
    assert.ok(over <= 1, `${where}: the page overflows sideways by ${over}px`);
  };
  const within = (box, what, w = width, h = height) => {
    assert.ok(box, `${what} has no box`);
    assert.ok(box.x >= -1 && box.x + box.width <= w + 1, `${what} is off screen sideways: ${JSON.stringify(box)}`);
    assert.ok(box.y >= -1 && box.y + box.height <= h + 1, `${what} is off screen: ${JSON.stringify(box)}`);
  };

  const nav = page.locator("#room-list");
  const navToggle = page.getByRole("button", { name: "Open room list" });
  assert.equal(await nav.isVisible(), false, "the room list starts as a closed drawer");
  await within(await navToggle.boundingBox(), "the room-list button");
  await noOverflow(page, "the room list closed");

  // The drawer opens over the conversation, and creating a room from it puts it away.
  await navToggle.tap();
  await nav.waitFor({ state: "visible" });
  await nav.getByRole("button", { name: "Create a room" }).tap();
  const dialog = page.getByRole("dialog", { name: "Create a room" });
  await dialog.waitFor();
  const sheet = await dialog.boundingBox();
  within(sheet, "the create-room dialog");
  assert.ok(sheet.width >= width - 2, `the dialog should span the phone: ${JSON.stringify(sheet)}`);

  await page.getByLabel("Name").fill("Mobile standup");
  await dialog.getByRole("button", { name: "Create", exact: true }).tap();
  await page.getByRole("heading", { name: "Mobile standup" }).waitFor();
  await nav.waitFor({ state: "hidden" });
  await noOverflow(page, "the room");

  // The room header keeps its actions on screen (a hamburger, the room, invite,
  // members and settings).
  for (const button of await page.locator(".room-header button").all()) {
    within(await button.boundingBox(), `a room header button (${await button.getAttribute("aria-label")})`);
  }

  // Typing: 16px keeps iOS from zooming, and the composer sits above the bottom.
  const composer = composerOf(page);
  await composer.waitFor();
  assert.equal(await composer.evaluate((el) => getComputedStyle(el).fontSize), "16px", "the composer should not trigger iOS zoom");
  await within(await composer.boundingBox(), "the message composer");
  await composer.fill("Phone check");
  await composer.press("Enter");
  await page.getByText("Phone check").waitFor();
  // Wait for the optimistic copy to be replaced by the server's event, so the
  // tap lands on the article that stays.
  await page.locator("article.pending").first().waitFor({ state: "detached" });

  // A tap on a message shows its actions (there is no hover on a phone).
  const message = page.locator("article", { hasText: "Phone check" }).first();
  await message.locator(".body").tap();
  const toolbar = message.locator(".toolbar");
  await toolbar.waitFor({ state: "visible" });
  within(await toolbar.boundingBox(), "a message's actions");

  // A thread is a sheet over the room, as wide as the phone.
  await message.getByTitle("Reply in thread").tap();
  const thread = page.locator(".thread-panel");
  await thread.waitFor();
  const threadBox = await thread.boundingBox();
  within(threadBox, "the thread");
  assert.ok(threadBox.width >= width - 1, `the thread should use the full width: ${JSON.stringify(threadBox)}`);
  await noOverflow(page, "the thread");
  await page.getByRole("button", { name: "Close thread" }).tap();
  await thread.waitFor({ state: "detached" });

  // The member list is one too.
  await page.getByRole("button", { name: "Members" }).tap();
  const memberList = page.locator("aside.panel", { hasText: "Members —" });
  await memberList.waitFor();
  const memberBox = await memberList.boundingBox();
  within(memberBox, "the member list");
  assert.ok(memberBox.width >= width - 1, `the member list should use the full width: ${JSON.stringify(memberBox)}`);
  await page.getByRole("button", { name: "Close members" }).tap();
  await memberList.waitFor({ state: "detached" });

  // An older, narrower phone: 320px is the narrowest width still in use.
  await page.setViewportSize({ width: 320, height: 568 });
  await noOverflow(page, "the room at 320px");
  for (const button of await page.locator(".room-header button").all()) {
    within(await button.boundingBox(), `a room header button at 320px (${await button.getAttribute("aria-label")})`, 320, 568);
  }
  within(await composer.boundingBox(), "the composer at 320px", 320, 568);
  await page.setViewportSize(PHONE.viewport);
  await s.screenshot(page, "mobile-room");

  // The scrim closes the drawer.
  await navToggle.tap();
  await nav.waitFor({ state: "visible" });
  await page.locator(".nav-scrim").tap({ position: { x: width - 20, y: 300 } });
  await nav.waitFor({ state: "hidden" });

  // A space's home page has its own room-list button, and fits like the rest.
  await page.getByRole("button", { name: "Create a space" }).tap();
  const spaceDialog = page.getByRole("dialog", { name: "Create a space" });
  await spaceDialog.waitFor();
  within(await spaceDialog.boundingBox(), "the create-space dialog");
  await page.getByLabel("Space name").fill("Mobile space");
  await spaceDialog.getByRole("button", { name: "Create space" }).tap();
  await page.getByRole("heading", { name: "general" }).waitFor({ timeout: 20000 });
  await navToggle.tap();
  await nav.waitFor({ state: "visible" });
  await nav.getByRole("link", { name: "Browse rooms" }).tap();
  await page.getByRole("heading", { name: "Mobile space" }).waitFor();
  await noOverflow(page, "the space home");
  await within(await navToggle.boundingBox(), "the space home's room-list button");
  within(await page.locator(".hero").boundingBox(), "the space home header");
  await s.screenshot(page, "mobile-space");

  // The admin console fits too: its tabs scroll rather than widening the page.
  const adminPage = await s.login(eng, "admin", "Chat Admin", PHONE);
  await adminPage.getByRole("button", { name: "Open room list" }).tap();
  await adminPage.locator("#room-list").getByRole("link", { name: "Server admin" }).tap();
  await adminPage.locator(".admin").waitFor();
  await adminPage.getByText("active users").waitFor();
  await noOverflow(adminPage, "the admin console");
  assert.ok(
    await adminPage.locator(".tabs").evaluate((el) => el.scrollWidth > el.clientWidth),
    "the admin tabs should scroll rather than squeeze",
  );
  await adminPage.getByRole("button", { name: "Users", exact: true }).tap();
  await adminPage.getByText("@alice:eng.localhost").first().waitFor();
  await s.screenshot(adminPage, "mobile-admin");
}
