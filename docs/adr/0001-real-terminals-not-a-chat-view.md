# Real terminals, not a chat view

Each session is the CLI's own terminal interface, run in a pseudo-terminal and shown in the browser. We considered drawing our own conversation view over each CLI's structured protocol, as Switchboard does, but that needs separate code per CLI, trails every CLI release, and loses native features. The cost is that the dashboard learns a session's state from hooks, status lines and transcripts instead of from one clean protocol.
