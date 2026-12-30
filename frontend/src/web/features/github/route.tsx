import { lazy } from 'react'
import { useSearchParams } from 'react-router'

// The route's entry point. The initial bundle preloads only this module for
// the route; the page, its copy and its styles load when it is opened.
const Page = lazy(async () => ({
  default: (await import('./GitHubPage')).GitHubPage,
}))

// `?review=<ticketId>`: the change of one ticket, in a chunk of its own.
const Review = lazy(async () => ({
  default: (await import('./Review')).Review,
}))

export default function GitHubRoute() {
  const review = useSearchParams()[0].get('review')
  return review ? <Review key={review} ticketId={review} /> : <Page />
}
