/**
 * What the customer actually sees, and what must never reach the DOM.
 *
 * The first group is the bug this component was written for: Markdown markers
 * arriving as literal characters. The second is the reason it does not use
 * `dangerouslySetInnerHTML` — a reply is text from a model, and a model can be
 * talked into writing a `<script>` tag.
 */

import { describe, expect, it } from 'vitest';
import { render, screen } from '@testing-library/react';
import AgentMessage, { escapeHtml } from './AgentMessage';

describe('markers are rendered, not shown', () => {
  it('turns **bold** into a bold element with no stars left over', () => {
    const { container } = render(
      <AgentMessage text="Order **ORD70401** is out for delivery." />,
    );

    expect(container.querySelector('strong')).toHaveTextContent('ORD70401');
    expect(container.textContent).toBe('Order ORD70401 is out for delivery.');
    expect(container.textContent).not.toContain('**');
  });

  it('turns a dash list into list items with no dashes left over', () => {
    const { container } = render(
      <AgentMessage text={'Here is where things stand:\n\n- Collected\n- In transit\n- Out for delivery'} />,
    );

    const items = container.querySelectorAll('li');
    expect(items).toHaveLength(3);
    expect(items[0]).toHaveTextContent('Collected');
    expect(items[2]).toHaveTextContent('Out for delivery');
    expect(container.textContent).not.toMatch(/^-|\n-/);
  });

  it('keeps a nested list nested', () => {
    const { container } = render(
      <AgentMessage text={'- Parcel\n    - Collected\n    - In transit'} />,
    );
    expect(container.querySelectorAll('ul ul')).toHaveLength(1);
  });

  it('renders ### Title as a styled line, not as the characters ###', () => {
    const { container } = render(<AgentMessage text={'### Delivery update\n\nIt is late.'} />);

    expect(container.textContent).not.toContain('###');
    expect(screen.getByText('Delivery update')).toBeInTheDocument();
  });

  it('keeps a single line break as a line break', () => {
    // The sign-off is two lines. Standard Markdown folds a lone newline into
    // a space and rendered "Best regards, Customer Support" on one line.
    const { container } = render(
      <AgentMessage text={'Thanks for your patience.\n\nBest regards,\nCustomer Support'} />,
    );
    const signoff = container.querySelectorAll('p')[1];
    expect(signoff.querySelector('br')).not.toBeNull();
    expect(signoff.innerHTML).toMatch(/Best regards,<br>\s*Customer Support/);
  });

  it('does not turn a line break inside a list into a stray break between items', () => {
    const { container } = render(<AgentMessage text={'- one\n- two'} />);
    expect(container.querySelectorAll('li')).toHaveLength(2);
    expect(container.querySelectorAll('ul br')).toHaveLength(0);
  });

  it('keeps paragraphs apart', () => {
    const { container } = render(<AgentMessage text={'First line.\n\nSecond line.'} />);
    expect(container.querySelectorAll('p').length).toBeGreaterThanOrEqual(2);
  });

  it('renders plain prose unchanged', () => {
    const text = 'Your parcel is with Evri and is due on 18 December 2026.';
    const { container } = render(<AgentMessage text={text} />);
    expect(container.textContent).toBe(text);
  });

  it('leaves an order reference and an amount exactly as written', () => {
    const { container } = render(
      <AgentMessage text="We have refunded **£42.99** against order **SO-118904**." />,
    );
    expect(container.textContent).toContain('£42.99');
    expect(container.textContent).toContain('SO-118904');
  });

  it('opens a link in a new tab without handing it the opener', () => {
    const { container } = render(<AgentMessage text="See https://example.com/track for more." />);

    const link = container.querySelector('a');
    expect(link).not.toBeNull();
    expect(link).toHaveAttribute('target', '_blank');
    expect(link!.getAttribute('rel')).toContain('noopener');
    expect(link!.getAttribute('rel')).toContain('noreferrer');
  });
});

describe('HTML in a reply is text, never markup', () => {
  it('shows a script tag as characters and creates no script element', () => {
    const payload = '<script>window.__pwned = true</script>';
    const { container } = render(<AgentMessage text={`Here you go: ${payload}`} />);

    expect(container.querySelector('script')).toBeNull();
    expect(container.textContent).toContain(payload);
    expect((window as unknown as Record<string, unknown>).__pwned).toBeUndefined();
  });

  it('shows an onerror image as characters and creates no img element', () => {
    const payload = '<img src=x onerror="window.__pwned = true">';
    const { container } = render(<AgentMessage text={payload} />);

    expect(container.querySelector('img')).toBeNull();
    expect(container.textContent).toContain(payload);
    expect((window as unknown as Record<string, unknown>).__pwned).toBeUndefined();
  });

  it('shows an iframe as characters and creates no iframe element', () => {
    // No URL in the payload on purpose. remark-gfm turns a bare URL into a
    // link even inside escaped text, which rearranges the characters around
    // it; that is covered separately below.
    const payload = '<iframe srcdoc="evil"></iframe>';
    const { container } = render(<AgentMessage text={payload} />);

    expect(container.querySelector('iframe')).toBeNull();
    expect(container.textContent).toContain(payload);
  });

  it('never gives a link a javascript: href', () => {
    const { container } = render(<AgentMessage text="[click](javascript:alert(1))" />);

    const href = container.querySelector('a')?.getAttribute('href') ?? '';
    expect(href.toLowerCase()).not.toContain('javascript:');
  });

  it('never gives a link a data: href', () => {
    const { container } = render(
      <AgentMessage text="[click](data:text/html,<script>alert(1)</script>)" />,
    );

    const href = container.querySelector('a')?.getAttribute('href') ?? '';
    expect(href.toLowerCase()).not.toContain('data:text/html');
  });

  it('does not let an anchor in the reply become a real link', () => {
    const payload = '<a href="javascript:alert(1)">click</a>';
    const { container } = render(<AgentMessage text={payload} />);

    expect(container.querySelector('a')).toBeNull();
    expect(container.textContent).toContain('javascript:alert(1)');
  });

  it('never produces an inline event handler attribute', () => {
    const { container } = render(
      <AgentMessage text='<div onclick="window.__pwned = true">hi</div>' />,
    );

    // Not a string search of innerHTML: the word "onclick" is *supposed* to
    // appear there, as the escaped text the customer can see. What must not
    // exist is an element carrying it as an attribute.
    for (const element of Array.from(container.querySelectorAll('*'))) {
      for (const attribute of Array.from(element.attributes)) {
        expect(attribute.name.toLowerCase()).not.toMatch(/^on/);
      }
    }
    expect(container.textContent).toContain('onclick');
  });
});

describe('escapeHtml', () => {
  it('escapes the two characters that start markup', () => {
    expect(escapeHtml('<b>hi</b>')).toBe('&lt;b&gt;hi&lt;/b&gt;');
  });

  it('leaves the ampersand alone', () => {
    expect(escapeHtml('Tom & Jerry')).toBe('Tom & Jerry');
  });

  it('renders an entity a reply contains as the character it names', () => {
    // Standard Markdown behaviour, and text either way. Asserted so that the
    // reasoning in the component is checked rather than assumed: escaping `&`
    // would not change this, because the pipeline resolves references twice.
    const { container } = render(<AgentMessage text="&lt;not a tag&gt;" />);
    expect(container.textContent).toBe('<not a tag>');
    expect(container.querySelector('p')!.children).toHaveLength(0);
  });

  it('leaves text with none of those characters alone', () => {
    expect(escapeHtml('Order ORD70401 — £42.99')).toBe('Order ORD70401 — £42.99');
  });
});

describe('empty and whitespace replies', () => {
  it.each(['', '   ', '\n\n'])('renders %j without throwing', (text) => {
    expect(() => render(<AgentMessage text={text} />)).not.toThrow();
  });
});
