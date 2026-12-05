import React from 'react';
import { withToken } from '../stand';

// **жирный** и [текст](https://…) без HTML-инъекций
function renderInline(text, keyBase) {
  const nodes = [];
  const re = /\*\*(.+?)\*\*|`([^`]+)`|\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g;
  let last = 0; let m; let i = 0;
  while ((m = re.exec(text)) !== null) {
    if (m.index > last) nodes.push(text.slice(last, m.index));
    if (m[1] !== undefined) nodes.push(<strong key={`${keyBase}-${i}`}>{m[1]}</strong>);
    else if (m[2] !== undefined) nodes.push(<code key={`${keyBase}-${i}`}>{m[2]}</code>);
    else {
      const url = withToken(m[4]);
      nodes.push(url ? <a key={`${keyBase}-${i}`} href={url} target="_blank" rel="noopener noreferrer">{m[3]}</a> : m[3]);
    }
    last = re.lastIndex; i++;
  }
  if (last < text.length) nodes.push(text.slice(last));
  return nodes;
}

export default function MessageText({ text, preserveWhitespace = false }) {
  return String(text || '').split('\n').map((line, i) => {
    const content = renderInline(line, i);
    return preserveWhitespace ? (
      <React.Fragment key={i}>{i > 0 && '\n'}{content}</React.Fragment>
    ) : <p key={i}>{content}</p>;
  });
}
