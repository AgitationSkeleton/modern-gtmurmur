# Security

This service intentionally publishes an unauthenticated, unencrypted TCP status
feed. Choose public channel IDs deliberately, and obtain any consent needed to
publish participant names. `show_users` defaults to false; enabling it exposes
names, session/user IDs, channel membership, mute/deafen flags and online time
for allowed channels. GameTracker derives player counts from that visible list.

The bridge does not serialize addresses, certificates, operating systems, plugin
identities, channel descriptions or user comments. It never accepts administrative
commands from public query clients. Ice access is restricted to loopback and
uses only read operations with the separate read secret.

- Never forward the Ice administration port.
- Use separate, unpredictable Ice read/write secrets. Give this program only the
  read secret; never put the write secret in its config.
- Do not put passwords or account details in `connect_url`; validation rejects
  userinfo, query strings and fragments because this URL is publicly returned.
- Restrict local config permissions and keep real configs, databases, keys,
  backups and logs out of source control and releases.
- Keep Mumble, Python and the appropriate Ice SDK maintained. Third-party
  dependency terms and support lifecycles apply independently.
- Bounded clients, request deadlines, response sizes, per-source rate limits and
  cached snapshots limit application work. They do not prevent a volumetric
  attack from saturating the network connection.

Report vulnerabilities using GitHub's private vulnerability reporting when
available. Do not paste credentials, real user data or private configs into issues.
