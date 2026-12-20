import { lazy } from 'react'

// The route's entry point. The initial bundle preloads only this module for
// the route; the page and the chunks it shares load when it is opened.
const Page = lazy(async () => ({
  default: (await import('./TimelinePage')).TimelinePage,
}))

export default function TimelineRoute() {
  return <Page />
}
