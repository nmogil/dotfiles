require("rex-image-paste").setup()
rex.bind("cmd+shift+v", "image_paste")

if rex.match then
  rex.set("resume.trust.pi", { command = { "pi", "--session", rex.match.uuid } })
  rex.set("resume.trust.pi_profile", {
    command = { "pi", "--agent-dir", rex.match.under("~/.pi"), "--session", rex.match.uuid },
  })
  rex.set("resume.trust.pi_profile_sessions", {
    command = {
      "pi", "--agent-dir", rex.match.under("~/.pi"),
      "--session-dir", rex.match.under("~/.pi"), "--session", rex.match.uuid,
    },
  })
end

local config_dir = package.path:match("^([^;]*)%?%.lua")
if not config_dir then
  error("dotfiles: cannot find the Rex config directory in package.path", 0)
end
local function file_exists(path)
  local file = io.open(path, "r")
  if file then
    file:close()
    return true
  end
  return false
end
if file_exists(config_dir .. "dotfiles_private.lua")
  or file_exists(config_dir .. "dotfiles_private/init.lua") then
  require("dotfiles_private")
end
