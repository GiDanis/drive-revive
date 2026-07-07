# Publishing To GitHub

The project is ready to be published as a small standalone repository.

## Recommended Repository Name

`drive-revive`

## Before Publishing

Do not commit local diagnostic reports. They are ignored by `.gitignore` because they may contain hostnames, disk serial numbers and kernel logs.

Check what would be committed:

```bash
git status --short
git check-ignore -v reports/*.md
```

## Publish With GitHub CLI

Install and authenticate `gh`:

```bash
sudo apt install gh
gh auth login
```

Create and push the public repository:

```bash
git init
git add .
git commit -m "Initial Drive Revive release"
gh repo create drive-revive --public --source=. --remote=origin --push
```

## Publish With Existing Remote

If you create the repository manually on GitHub, use:

```bash
git init
git add .
git commit -m "Initial Drive Revive release"
git branch -M main
git remote add origin https://github.com/GiDanis/drive-revive.git
git push -u origin main
```
