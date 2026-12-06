// Rich text in messages: the HTML `formatted_body` (format org.matrix.custom.html)
// that agents send for their Markdown, and that other clients send for people.
// It comes from the network, so it is always sanitized before it is shown: only the
// formatting tags the Matrix spec suggests, links to http(s) and mailto, no
// images, styles, scripts or event handlers.
import DOMPurify from "dompurify";

const TAGS = [
  "p", "br", "hr", "div", "span",
  "h1", "h2", "h3", "h4", "h5", "h6",
  "b", "i", "u", "s", "del", "strike", "strong", "em", "sup", "sub", "code", "pre", "blockquote",
  "ul", "ol", "li",
  "table", "thead", "tbody", "tr", "th", "td", "caption",
  "a", "details", "summary",
];

const MATRIX_TO = /^https:\/\/matrix\.to\/#\/(@[^/?]+)/;

let hooked = false;

function addHooks(): void {
  if (hooked) return;
  hooked = true;
  DOMPurify.addHook("afterSanitizeAttributes", (node) => {
    if (node.tagName === "A") {
      const href = node.getAttribute("href") ?? "";
      node.setAttribute("target", "_blank");
      node.setAttribute("rel", "noopener noreferrer");
      // A pill for a user mention (<a href="https://matrix.to/#/@user:server">).
      const user = MATRIX_TO.exec(href)?.[1];
      if (user) {
        node.setAttribute("class", "mention");
        node.setAttribute("data-user", decodeURIComponent(user));
      } else node.removeAttribute("class");
    } else if (node.tagName === "CODE") {
      // Only the language of a code block ("language-python").
      const lang = (node.getAttribute("class") ?? "").split(/\s+/).find((c) => /^language-[\w+-]+$/.test(c));
      if (lang) node.setAttribute("class", lang);
      else node.removeAttribute("class");
    } else {
      node.removeAttribute("class");
    }
  });
}

/** Safe HTML for a message's formatted_body. */
export function sanitizeHtml(html: string): string {
  addHooks();
  return DOMPurify.sanitize(html, {
    ALLOWED_TAGS: TAGS,
    ALLOWED_ATTR: ["href", "start", "class", "data-user", "target", "rel"],
    ALLOWED_URI_REGEXP: /^(?:https?:|mailto:)/i,
    // The reply fallback (<mx-reply>) goes with its content: the client shows replies itself.
    ADD_FORBID_CONTENTS: ["mx-reply"],
  });
}
