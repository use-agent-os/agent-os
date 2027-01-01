/**
 * Work that goes on: eight dots in two rows, with a light that runs round them
 * (chat-thread.css). Decoration: the words beside it say what is going on.
 */
export function WorkingDots() {
  return (
    <span className="chat-dots" aria-hidden>
      {Array.from({ length: 8 }, (_, i) => (
        <span key={i} />
      ))}
    </span>
  )
}
