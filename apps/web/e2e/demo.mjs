// Walks through the whole product in a real browser, checks every step and records it.
//
//   node e2e/demo.mjs http://localhost:8000 ACCESS_TOKEN
//
// It needs an administrator token for a freshly seeded demo tenant, because it asks questions, decides a review
// and publishes two documents. It sends nothing to Slack. Run the benchmark for the development questions there first, because the last scene
// shows its result. It uses the installed Microsoft Edge. Results go to docs/demo.

import { mkdirSync, readdirSync, renameSync, rmSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { chromium } from "playwright-core";

const [base = "http://localhost:8000", token = process.env.REVWISE_TOKEN] = process.argv.slice(2);
if (!token) throw new Error("Give an access token as the second argument.");
const root = resolve(dirname(fileURLToPath(import.meta.url)), "../../..");
const out = join(root, "docs", "demo");
const corrected = join(root, "fixtures", "synthetic_oem", "corrected");
const drafts = join(root, "fixtures", "synthetic_oem", "drafts");
const size = { width: 1280, height: 800 };
const QUESTION = "Can SEAL-204 Revision B be used on machine PX40-1642, and does the existing service procedure remain valid?";
const AGAIN = "Which SEAL-204 revision fits machine PX40-1642 now, and can procedure SP-04 be followed on it?";

rmSync(join(out, "tmp"), { recursive: true, force: true });
mkdirSync(join(out, "tmp"), { recursive: true });
const browser = await chromium.launch({ channel: "msedge" });
const context = await browser.newContext({ viewport: size, colorScheme: "light", recordVideo: { dir: join(out, "tmp"), size } });
const page = await context.newPage();
page.setDefaultTimeout(20_000);
const problems = [];
page.on("pageerror", (error) => problems.push(error.message));

const pause = (seconds) => page.waitForTimeout(seconds * 1000);
/** Show a caption long enough to be read. */
async function say(text, seconds = 2 + text.length / 22) {
  await page.evaluate((words) => {
    // An open dialog covers the page, so the caption has to be inside it.
    const place = document.querySelector("dialog[open]") ?? document.body;
    document.getElementById("caption")?.remove();
    const box = Object.assign(document.createElement("div"), { id: "caption", textContent: words });
    box.setAttribute("aria-hidden", "true");
    box.style.cssText = "position:fixed;left:50%;bottom:28px;transform:translateX(-50%);max-width:900px;padding:14px 24px;" +
      "border-radius:12px;background:#0b2530;color:#fff;font:600 19px/1.4 system-ui;z-index:99;box-shadow:0 6px 24px #0005;text-align:center";
    place.append(box);
  }, text);
  console.log("-", text);
  await pause(seconds);
}
const picture = async (name) => {
  await page.evaluate(() => document.getElementById("caption")?.remove());
  await page.screenshot({ path: join(out, `${name}.png`) });
};
const button = (name) => page.getByRole("button", { name, exact: true });
const go = async (name) => page.getByRole("navigation").getByRole("link", { name }).click();

async function ask(question, status) {
  await go("Ask");
  await page.getByLabel("What do you need to know?").fill(question);
  await pause(1);
  await button("Investigate").click();
  await page.getByText("The steps appear below as they happen").waitFor();
  await say("The agent decides which tools to call. Each step appears as it happens.", 5);
  await page.getByRole("region", { name: "Answer" }).waitFor({ timeout: 180_000 });
  // The badge begins with a symbol, so only its end is compared.
  await page.getByRole("main").getByText(new RegExp(`${status}$`)).first().waitFor();
}

async function publish(file, title, resolved) {
  await go("Documents");
  await page.getByLabel(/^File/).setInputFiles(join(corrected, file));
  await button("Upload").click();
  await page.getByRole("heading", { name: title }).waitFor();
  await button("Publish").waitFor({ timeout: 60_000 });
  await pause(1.5);
  await button("Publish").click();
  await page.getByText(`Resolved: `).filter({ hasText: resolved }).waitFor();
}

try {
  await page.goto(base);
  await page.getByLabel(/Access token/).fill(token);
  await button("Sign in").click();
  await page.getByLabel("What do you need to know?").waitFor();
  await say("REVWISE answers whether an engineering change affects a part, a machine or a procedure.");
  await say("All companies, parts and documents in this demo are fictional.");

  await go("Documents");
  await page.getByText("ECN-0241 Mechanical shaft seal revision change").waitFor();
  await say("It works from change notices, service manuals, catalogs, parts lists and a machine register.");

  await go("Disagreements");
  await page.getByText("Look here first").first().waitFor();
  await say("Nobody asked yet, but REVWISE has already found where the current documents contradict each other.");
  await picture("7-disagreements");
  await go("Documents");

  await page.getByRole("link", { name: /^ECN-0241/ }).first().click();
  const used = page.getByRole("table", { name: "Where SEAL-204 is used" });
  await used.waitFor();
  await used.scrollIntoViewIfNeeded();
  await say("A change notice shows the machines it covers, and every procedure and list that names the changed part.");
  await picture("0-impact");

  await ask(QUESTION, "Review required");
  await page.evaluate(() => window.scrollTo(0, 0));
  await say("The documents disagree, so there is no yes. The answer says what needs a decision.");
  await picture("1-answer");
  const conflict = page.getByRole("table").first();
  await conflict.scrollIntoViewIfNeeded();
  await page.mouse.wheel(0, 260);
  await say("The change notice says fit Revision C. The manual and the catalog still say B.");
  await conflict.getByRole("row", { name: /Service Manual, Revision 2/ }).getByRole("button").first().click();
  await page.getByRole("dialog").getByRole("img").waitFor();
  await pause(1);
  await say("Every statement opens at its exact place in the source.");
  await picture("2-evidence");
  await page.getByRole("button", { name: "Close" }).click();

  await button("Draft an impact report").click();
  await page.getByRole("heading", { name: "Impact report (draft)" }).scrollIntoViewIfNeeded();
  await page.getByText("What the rules decided").waitFor();
  await say("An impact report collects the affected parts, the rules' decisions and the evidence. It can be downloaded.");

  const open = button("Open a review case");
  if (await open.isVisible()) await open.click(); // the agent has usually opened it already
  await page.getByRole("link", { name: "Go to the review case" }).click();
  await button("Take this case").click();
  await page.getByText("Assigned to you.").waitFor();
  await page.getByLabel(/Decision and reason/).fill("Fit Revision C from PX40-1600 onward. Correct the manual and the catalog.");
  await page.getByLabel(/Decision and reason/).scrollIntoViewIfNeeded();
  await say("A person decides, with a reason that is recorded. The software cannot approve anything itself.");
  await button("Approve").click();
  await page.getByText(/^.?Approved$/).first().waitFor();
  await picture("3-review");
  await button("Draft a Slack message").click();
  const message = page.getByRole("region", { name: "Slack message" });
  await message.getByText(/^Engineering decision/).waitFor();
  await message.scrollIntoViewIfNeeded();
  await page.mouse.wheel(0, 200);
  await say("The approved decision becomes a message for Slack. It is sent once, and only if an administrator says so.");
  await picture("8-slack");

  await publish("PX40-service-manual-r3.pdf", "PX-40 Service Manual, Revision 3", "SCR-825 quantity");
  await say("The corrected manual is uploaded, read and published. That settles two disagreements.");
  await publish("PX40-parts-catalog-r5.xlsx", "PX-40 Parts Catalog, Revision 5", "SEAL-204 revision");
  await say("The corrected catalog settles the seal.");
  await picture("4-published");

  await ask(AGAIN, "Confirmed");
  await page.evaluate(() => window.scrollTo(0, 0));
  await say("Now the current documents agree, and the same machine gets a clear answer.");
  await picture("5-confirmed");

  await go("Documents");
  await page.getByLabel(/^File/).setInputFiles(join(drafts, "ECN-0262.pdf"));
  await button("Upload").click();
  const todo = page.getByText(/to be updated first/);
  await todo.waitFor({ timeout: 60_000 });
  await todo.scrollIntoViewIfNeeded();
  await page.mouse.wheel(0, 250);
  await say("This change is still a draft. REVWISE shows which documents must be updated before it is released.");
  await picture("9-before-release");

  await go("Evaluation");
  await page.getByRole("heading", { name: "50 development cases", exact: true }).waitFor();
  await page.getByRole("table").first().scrollIntoViewIfNeeded();
  await say("Each model is measured on the same questions, and unsafe answers are counted separately.");
  await picture("6-evaluation");
  if (problems.length) throw new Error(`Errors in the page: ${problems.join("; ")}`);
  console.log("PASSED");
} finally {
  await context.close();
  await browser.close();
}
const [recording] = readdirSync(join(out, "tmp"));
renameSync(join(out, "tmp", recording), join(out, "revwise-demo.webm"));
rmSync(join(out, "tmp"), { recursive: true });
