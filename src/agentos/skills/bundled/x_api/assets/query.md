# X search queries

Condensed from X's [query guide](https://docs.x.com/x-api/posts/search/integrate/build-a-query),
[operator list](https://docs.x.com/x-api/posts/search/integrate/operators) and
[changelog](https://docs.x.com/changelog), read 2026-12-22. Applies to
`search`, `count` and the search half of `thread`.

## Limits

| | Recent (default) | `--archive` |
|---|---|---|
| Covers | last 7 days | all public posts |
| Query length, self-serve | 512 characters | 1,024 characters |
| Posts per request | 10-100 | 10-500 |
| Rate limit per app | 450 / 15 min | 300 / 15 min, 1 / second |

## Operators

Usable alone: keywords, `"exact phrase"`, `#tag`, `@user`, `from:`, `to:`,
`url:`, `retweets_of:`, `conversation_id:`, `in_reply_to_tweet_id:`,
`quotes_of_tweet_id:`, `retweets_of_tweet_id:`.

Only next to one of those: `is:retweet`, `is:reply`, `is:quote`, `has:links`,
`has:media`, `has:images`, `has:video_link`, `has:hashtags`, `has:mentions`,
`lang:`.

`from:` takes a handle or a numeric user id. A leading `-` negates. There is
no operator for Articles: search `from:user has:links` and look for
`kind: article`.

## Recent changes

- **`OR` now binds tighter than AND** (since 2026-12-04): `ipad iphone OR
  android` means `ipad (iphone OR android)`. Parentheses avoid the question.
- Keyword searches no longer return retweets.
- `min_likes:`, `min_replies:` and `min_reposts:` were deprecated on
  2026-01-19. To rank by engagement, use `--sort relevancy` or sort on
  `metrics` after reading.
- Objects returned through expansions have been billed since 2026-11-22
  ([announcement](https://devcommunity.x.com/t/inform-x-api-ppu-expansions-update/279110)).
