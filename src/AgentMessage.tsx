/**
 * The agent's reply, rendered.
 *
 * The backend sends a small amount of Markdown — bold around a key fact, a
 * short `-` list, paragraphs. Until now the chat put that text in a
 * `whitespace-pre-wrap` div, so customers read `**ORD70401**` with the stars
 * still on it.
 *
 * Two rules this file exists to keep:
 *
 * 1. **No HTML from the reply ever becomes HTML.** There is no
 *    `dangerouslySetInnerHTML` here and no `rehype-raw`, and on top of that
 *    `escapeHtml` turns `<` into an entity before the Markdown parser sees
 *    it. That last step is belt and braces: it means a `<script>` in a reply
 *    is displayed as the characters a customer typed, rather than relying on
 *    the parser's default to drop it. `AgentMessage.test.tsx` asserts both
 *    halves — that the text is visible, and that no script or img element
 *    exists in the DOM.
 *
 * 2. **Only the agent's side is Markdown.** A customer's own message stays
 *    plain text, because rendering what they typed would let their words
 *    change shape in the transcript.
 */

import ReactMarkdown from 'react-markdown';
import remarkBreaks from 'remark-breaks';
import remarkGfm from 'remark-gfm';
import type { Components } from 'react-markdown';

/**
 * Render any HTML in the reply as the characters it is made of.
 *
 * Only `<` and `>`. Escaping `&` as well was the first attempt and it is
 * wrong: the Markdown pipeline resolves character references more than once,
 * so `&amp;lt;` comes back out as `<` rather than as the five characters
 * `&lt;`. The `&` escape therefore achieves nothing and makes the result
 * harder to reason about. Entities a reply contains are left to render the
 * ordinary Markdown way, which is as text either way.
 *
 * What this does guarantee is that a tag never reaches the parser as a tag.
 * Combined with the absence of `rehype-raw`, that is two independent reasons
 * a `<script>` in a reply is characters on the screen.
 */
export function escapeHtml(text: string): string {
  return text.replace(/</g, '&lt;').replace(/>/g, '&gt;');
}

/**
 * Tailwind for each element the reply is allowed to contain.
 *
 * Sized for a phone first: the body stays at the bubble's 14px, headings are
 * only slightly larger, and the list indent is small enough that a wrapped
 * bullet still has room for words.
 */
const components: Components = {
  p: ({ children }) => <p className="mb-2 last:mb-0 leading-relaxed">{children}</p>,

  strong: ({ children }) => (
    <strong className="font-semibold text-white">{children}</strong>
  ),
  em: ({ children }) => <em className="italic">{children}</em>,

  ul: ({ children }) => (
    <ul className="mb-2 last:mb-0 list-disc pl-5 space-y-1 marker:text-gray-500">
      {children}
    </ul>
  ),
  ol: ({ children }) => (
    <ol className="mb-2 last:mb-0 list-decimal pl-5 space-y-1 marker:text-gray-500">
      {children}
    </ol>
  ),
  li: ({ children }) => <li className="leading-relaxed">{children}</li>,

  // The backend normaliser turns headings into bold, so these should not
  // arrive. They are styled anyway rather than left to the browser's defaults,
  // which would put 32px serif-weight text inside a 14px chat bubble.
  h1: ({ children }) => (
    <p className="mb-2 mt-3 first:mt-0 font-semibold text-white text-[15px]">{children}</p>
  ),
  h2: ({ children }) => (
    <p className="mb-2 mt-3 first:mt-0 font-semibold text-white text-[15px]">{children}</p>
  ),
  h3: ({ children }) => (
    <p className="mb-2 mt-3 first:mt-0 font-semibold text-white">{children}</p>
  ),
  h4: ({ children }) => (
    <p className="mb-2 mt-3 first:mt-0 font-semibold text-white">{children}</p>
  ),
  h5: ({ children }) => (
    <p className="mb-2 mt-3 first:mt-0 font-semibold text-white">{children}</p>
  ),
  h6: ({ children }) => (
    <p className="mb-2 mt-3 first:mt-0 font-semibold text-white">{children}</p>
  ),

  // A reply should carry no links at all. If one appears — remark-gfm turns a
  // bare URL into one — it leaves this tab under its own power and carries no
  // reference back to the opener.
  a: ({ href, children }) => (
    <a
      href={href}
      target="_blank"
      rel="noopener noreferrer nofollow"
      className="text-amber-400 underline underline-offset-2 hover:text-amber-300 break-words"
    >
      {children}
    </a>
  ),

  code: ({ children }) => (
    <code className="px-1 py-0.5 rounded bg-[#2a2a2a] text-[13px] font-mono break-words">
      {children}
    </code>
  ),
  pre: ({ children }) => (
    <pre className="mb-2 last:mb-0 p-3 rounded-lg bg-[#171717] border border-[#2d2d2d] overflow-x-auto text-[13px]">
      {children}
    </pre>
  ),

  blockquote: ({ children }) => (
    <blockquote className="mb-2 last:mb-0 pl-3 border-l-2 border-[#3a3a3a] text-gray-300">
      {children}
    </blockquote>
  ),

  hr: () => <hr className="my-3 border-[#2d2d2d]" />,

  // Tables are excluded by the prompt, but remark-gfm can still build one. A
  // wrapper that scrolls keeps it from pushing the chat column wider than the
  // phone it is being read on.
  table: ({ children }) => (
    <div className="mb-2 last:mb-0 overflow-x-auto">
      <table className="w-full text-left border-collapse text-[13px]">{children}</table>
    </div>
  ),
  th: ({ children }) => (
    <th className="border border-[#2d2d2d] px-2 py-1 font-semibold text-white">{children}</th>
  ),
  td: ({ children }) => (
    <td className="border border-[#2d2d2d] px-2 py-1 align-top">{children}</td>
  ),
};

export default function AgentMessage({ text }: { text: string }) {
  return (
    <div className="text-sm text-gray-200 font-sans break-words">
      {/*
        remark-breaks: a single newline is a line break, as it is everywhere a
        person writes chat text. Standard Markdown folds it into a space, which
        ran the two-line sign-off together as "Best regards, Customer Support"
        -- seen in a screenshot of the real page, not in a test, because the
        tests checked for raw markers and this is the absence of one.
      */}
      <ReactMarkdown remarkPlugins={[remarkGfm, remarkBreaks]} components={components}>
        {escapeHtml(text)}
      </ReactMarkdown>
    </div>
  );
}
