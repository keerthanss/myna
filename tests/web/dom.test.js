import test from "node:test";
import assert from "node:assert/strict";

const XSS = '<img src=x onerror="alert(1)">';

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
    this.text = "";
  }
  get textContent() {
    if (this.children.length === 0) {
      return this.text;
    }
    return this.children.map((child) => child.textContent).join("");
  }
  set textContent(value) {
    this.text = String(value);
    this.children = [];
  }
  get firstChild() {
    return this.children[0] || null;
  }
  append(...nodes) {
    this.children.push(...nodes);
  }
  removeChild(node) {
    const at = this.children.indexOf(node);
    if (at >= 0) {
      this.children.splice(at, 1);
    }
    return node;
  }
}

const created = [];

globalThis.document = {
  createTextNode: (text) => new FakeTextNode(text),
  createElement: (tagName) => {
    const element = new FakeElement(tagName);
    created.push(element);
    return element;
  },
};

const { appendHighlighted, clear } = await import("../../server/web/js/dom.js");

test("appendHighlighted keeps hostile text as text nodes", () => {
  created.length = 0;
  const parent = new FakeElement("p");

  appendHighlighted(parent, `${XSS} said the cell`, "cell");

  assert.ok(created.length > 0);
  assert.ok(created.every((element) => element.tagName === "MARK"));
  assert.ok(!parent.children.some((node) => node.tagName === "IMG"));
  assert.equal(parent.textContent, `${XSS} said the cell`);
  const marks = parent.children.filter((node) => node.tagName === "MARK");
  assert.equal(marks.length, 1);
  assert.equal(marks[0].textContent, "cell");
});

test("clear removes every child node", () => {
  const parent = new FakeElement("p");
  parent.append(new FakeTextNode("a"), new FakeTextNode("b"));

  clear(parent);

  assert.equal(parent.children.length, 0);
  assert.equal(parent.firstChild, null);
});