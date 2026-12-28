import { lazy } from 'react'

// The route's entry point. The initial bundle preloads only this module for
// the route; the page, its copy and its styles load when it is opened.
const Page = lazy(async () => ({
  default: (await import('./GitHubPage')).GitHubPage,
}))

export default function GitHubRoute() {
  return <Page />
}
