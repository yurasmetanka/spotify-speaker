-- a stream that names its output (Spotify -> Marshall) keeps it. Otherwise WirePlumber
-- forgets the name once that output has been the default, and Spotify stays silent or goes to
-- the bridge's null sink after the speaker reconnects.
default_policy.policy["follow"] = false
