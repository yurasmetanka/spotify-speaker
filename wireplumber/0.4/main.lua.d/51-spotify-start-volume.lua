-- Spotify's slider controls the speaker itself (spotify-volume-sync.service), so its
-- stream must always stay at unity: never restore an old software volume onto it.
table.insert (stream_defaults.rules, {
  matches = { { { "node.name", "equals", "spotify" } } },
  apply_properties = { ["state.restore-props"] = false, ["state.restore-target"] = false },
})
