import test from "node:test";
import assert from "node:assert/strict";

class FakeTextNode {
  constructor(text) {
    this.nodeType = 3;
    this.textContent = String(text);
  }
}

class FakeElement {
  constructor(tagName) {
    this.nodeType = 1;
    this.tagName = String(tagName).toUpperCase();
    this.children = [];
    this.className = "";
    this.type = "";
    this.name = "";
    this.value = "";
  }
  get textContent() {
    return this.children.map((child) => child.textContent).join("");
  }
  append(...nodes) {
    this.children.push(...nodes);
  }
  insertBefore(node, before) {
    const at = this.children.indexOf(before);
    this.children.splice(at < 0 ? this.children.length : at, 0, node);
  }
  querySelector(selector) {
    if (selector === "button[type='submit']") {
      return this.children.find((child) => child.tagName === "BUTTON") || null;
    }
    return null;
  }
}

globalThis.document = {
  createTextNode: (text) => new FakeTextNode(text),
  createElement: (tagName) => new FakeElement(tagName),
};
globalThis.window = { location: { pathname: "/", assign() {} } };

function reply(payload) {
  return {
    status: 200,
    ok: true,
    headers: { get: () => "application/json" },
    json: async () => payload,
  };
}

function form() {
  const element = new FakeElement("form");
  element.append(new FakeElement("button"));
  return element;
}
const { addOverflowConsent } = await import(
  "../../server/web/js/overflow-consent.js"
);

test("the consent box is added only when the server offers overflow", async () => {
  globalThis.fetch = async () => reply({ available: true });
  const element = form();
  const box = await addOverflowConsent(element);
  assert.ok(box);
  assert.equal(box.type, "checkbox");
  assert.equal(box.name, "allow_overflow");
  assert.ok(!box.checked);
  assert.equal(element.children.length, 2);
  const field = element.children[0];
  const label = field.children[0];
  assert.equal(label.tagName, "LABEL");
  assert.match(label.textContent, /sending this audio to Groq/);
});

test("nothing is added when overflow is unavailable", async () => {
  globalThis.fetch = async () => reply({ available: false });
  const element = form();
  assert.equal(await addOverflowConsent(element), null);
  assert.equal(element.children.length, 1);
});

test("a failed status check adds nothing", async () => {
  globalThis.fetch = async () => {
    throw new Error("offline");
  };
  const element = form();
  assert.equal(await addOverflowConsent(element), null);
  assert.equal(element.children.length, 1);
});