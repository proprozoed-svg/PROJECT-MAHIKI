# Release steps (you do these)

Everything else is automated. You do steps 1 to 3 once, then step 4 for each release.

## 1. Create the PyPI project name (once)
- Make or log in to an account at https://pypi.org.
- Check the name `cross-agent-skills` is free at https://pypi.org/project/cross-agent-skills/. If it is taken, pick another name and change `name` in `cross-agent-skills/pyproject.toml` first.

## 2. Add a trusted publisher (once)
On PyPI, open "Your projects" → "Publishing" → "Add a new pending publisher" (for a project that does not exist yet). Fill in:
- Owner: `proprozoed-svg`
- Repository name: `PROJECT-MAHIKI`
- Workflow name: `publish.yml`
- Environment name: `pypi`

## 3. Create the GitHub environment (once)
In the repo: Settings → Environments → New environment → name `pypi`. Optional: add yourself as a required reviewer so each publish waits for your click.

## 4. Release
1. In `cross-agent-skills/pyproject.toml` set `version`, and move the CHANGELOG "Unreleased" items under the new version. Merge that PR into the branch you release from.
2. Create and push the tag, matching the version exactly:
   ```
   git tag cross-agent-skills-v0.1.0
   git push origin cross-agent-skills-v0.1.0
   ```
3. Open the Actions tab, approve the `pypi` environment if you set a reviewer, and wait for "publish". The workflow fails if the tag and the version disagree.
4. Check https://pypi.org/project/cross-agent-skills/ and try `pipx install cross-agent-skills`.

## If something fails
- "invalid-publisher": the names in step 2 do not match the workflow file exactly.
- "File already exists": that version was published before. Bump the version; PyPI never allows re-uploading the same version.
