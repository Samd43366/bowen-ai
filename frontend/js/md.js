// Render an answer: Markdown -> sanitised HTML -> [n] markers become source chips.

const ALLOWED_TAGS = ["p", "br", "ol", "ul", "li", "strong", "em", "b", "i", "code", "pre", "blockquote", "table", "thead", "tbody", "tr", "th", "td", "h3", "h4", "a", "hr"];

let hooked = false;
function sanitize(html) {
  const P = window.DOMPurify;
  if (!hooked) {
    P.addHook("afterSanitizeAttributes", (node) => {
      if (node.tagName === "A") {
        node.setAttribute("target", "_blank");
        node.setAttribute("rel", "noopener noreferrer");
      }
    });
    hooked = true;
  }
  return P.sanitize(html, { ALLOWED_TAGS, ALLOWED_ATTR: ["href"], ALLOWED_URI_REGEXP: /^https?:/i });
}

// Remove [n] markers (and a half-streamed "[1" at the end) when citations are hidden.
export function stripCitations(text) {
  return text.replace(/[ \t]*\[\d{1,2}\]/g, "").replace(/[ \t]*\[\d{0,2}$/, "");
}

export function renderAnswer(container, text, sourceCount, hide = false) {
  if (hide) { text = stripCitations(text); sourceCount = 0; }
  const html = sanitize(window.marked.parse(text, { gfm: true, breaks: false }));
  container.innerHTML = html;
  if (sourceCount > 0) addCitations(container, sourceCount);
}

function addCitations(root, max) {
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT, {
    acceptNode: (n) => (n.parentElement.closest("code, pre, a") || !/\[\d{1,2}\]/.test(n.nodeValue) ? NodeFilter.FILTER_REJECT : NodeFilter.FILTER_ACCEPT),
  });
  const nodes = [];
  while (walker.nextNode()) nodes.push(walker.currentNode);
  for (const node of nodes) {
    const parts = node.nodeValue.split(/(\[\d{1,2}\])/);
    const frag = document.createDocumentFragment();
    for (const part of parts) {
      const m = /^\[(\d{1,2})\]$/.exec(part);
      const n = m ? Number(m[1]) : 0;
      if (m && n >= 1 && n <= max) {
        const a = document.createElement("a");
        a.className = "cite";
        a.href = `#source-${n}`;
        a.dataset.n = String(n);
        a.setAttribute("aria-label", `Source ${n}`);
        a.textContent = String(n);
        frag.append(a);
      } else if (part) {
        frag.append(document.createTextNode(part));
      }
    }
    node.replaceWith(frag);
  }
}
