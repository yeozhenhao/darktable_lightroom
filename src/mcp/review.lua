-- SPDX-License-Identifier: GPL-3.0-or-later

local dt = require "darktable"
if not dt.configuration.has_gui then return end

local root = dt.configuration.config_dir .. "/"
local inbox = root .. "mcp-review.request"
local dr = dt.gui.views.darkroom
local controls = {
  exposure_ev = "iop/exposure/exposure",
  contrast = "iop/colorbalancergb/contrast",
  vibrance = "iop/colorbalancergb/global vibrance",
  saturation = "iop/colorbalancergb/global saturation",
  shadows = "iop/colorbalancergb/brilliance/shadows",
  highlights = "iop/colorbalancergb/brilliance/highlights",
}

local folder, originals

local function normalized(path)
  if dt.configuration.running_os == "windows" then return (path:gsub("\\", "/")) end
  return path
end

local function selected_folder()
  local selected
  local prompt = "select one folder or film roll in lighttable's collections panel, then call list_raws"
  for _, rule in ipairs(dt.gui.libs.collect.filter()) do
    if rule.item == "DT_COLLECTION_PROP_FOLDERS" or rule.item == "DT_COLLECTION_PROP_FILMROLL" then
      assert(not selected and rule.mode ~= "DT_LIB_COLLECT_MODE_AND_NOT", prompt)
      -- a parent folder selection includes a trailing star (src/libs/collect.c:3328)
      selected = normalized(rule.data):gsub("%*$", "")
      assert(selected ~= "" and not selected:find("[%%*\r\n]"), prompt)
    end
  end
  assert(selected, prompt)
  return selected
end

local function original(path)
  local parent, name = path:match("^(.*/)([^/]+)$")
  if folder ~= parent then
    -- reimporting an existing photo can reload stale XMP history (src/common/image.c:2265)
    originals = {}
    for _, image in ipairs(dt.films.new(parent)) do
      if image.duplicate_index == 0 then originals[image.filename] = image.id end
    end
    folder = parent
  end
  local image = originals[name] and dt.database.get_image(originals[name])
  if not image then
    image = dt.database.import(path)
    originals[name] = image.id
  end
  return image
end

local function current()
  -- reading the displayed image also flushes live history for copies and export (src/views/darkroom.c:207)
  if dt.gui.current_view().id == "darkroom" then return dr.display_image() end
end

local function show(image)
  local active = current()
  if not active then
    dt.gui.selection({image})
    dt.gui.current_view(dr)
    for i = 1, 100 do
      active = current()
      if active then break end
      dt.control.sleep(50)
    end
    assert(active, "could not enter darkroom")
  end
  if active.id == image.id then return end
  dr.display_image(image)
  for i = 1, 300 do
    active = current()
    if active and active.id == image.id then return end
    dt.control.sleep(50)
  end
  error("darkroom did not load the requested photo")
end

local function run(dir, request)
  local command = request:read("*l")
  local selected = selected_folder()
  if command == "folder" then return selected end
  local id, path = request:read("*l", "*l")
  assert(path:match("^(.*/)[^/]+$") == selected:gsub("/$", "") .. "/",
         "folder changed, call list_raws again")
  local image
  if id == "0" then
    assert(command == "preview", "preview the original first")
    image = original(path)
  else
    image = assert(dt.database.get_image(tonumber(id)), "photo no longer in catalog")
  end
  local filename = normalized(image.path):gsub("/$", "") .. "/" .. image.filename
  assert(filename == path, "catalog path changed")

  if command == "edit" then
    local active = current()
    assert(active and active.id == image.id, "selection changed, request a new preview")
    local changes = {}
    for line in request:lines() do
      local key, value = line:match("^([a-z_]+)=(.+)$")
      local action = assert(controls[key], "unknown control")
      changes[action] = assert(tonumber(value), "invalid adjustment")
    end
    local copy = image:duplicate_with_history()
    assert(copy.id ~= image.id, "could not duplicate photo")
    image = copy
    show(image)
    for action, value in pairs(changes) do
      assert(current().id == image.id, "selection changed during edit")
      local applied = dt.gui.action(action, "value", "set", value)
      assert(math.abs(applied - value) < 0.001, "could not adjust " .. action)
    end
  else
    assert(command == "preview" or command == "finish", "unknown command")
    show(image)
    if command == "finish" then
      local stars = tonumber(request:read("*l"))
      local export = request:read("*l") == "png"
      assert(dt.preferences.read("darktable", "write_sidecar_files", "string") ~= "never",
             "enable XMP sidecars in darktable storage preferences before finishing")
      assert(current().id == image.id, "selection changed before rating")
      image.rating = stars
      assert(image.rating == stars, "could not save star rating")
      if export then
        local png = dt.new_format("png")
        png.max_width, png.max_height = 0, 0
        assert(png:write_image(image, dir .. "export.png"), "PNG export failed")
      end
      return normalized(image.sidecar)
    end
  end

  assert(current().id == image.id, "selection changed before export")
  local jpeg = dt.new_format("jpeg")
  jpeg.max_width, jpeg.max_height, jpeg.quality = 1280, 1280, 90
  assert(jpeg:write_image(image, dir .. "preview.jpg"), "preview export failed")
  assert(not image.is_ldr, "expected a raw photo")
  assert(current().id == image.id, "selection changed during export")
  local result = {tostring(image.id)}
  for key, action in pairs(controls) do
    local value = dt.gui.action(action, "value", "set", "")
    assert(value == value, "unavailable control " .. action)
    table.insert(result, key .. "=" .. string.format("%.4f", value):gsub(",", "."))
  end
  return table.concat(result, "\n")
end

local function poll()
  local ticket = io.open(inbox, "rb")
  if not ticket then return end
  local name = ticket:read("*l")
  ticket:close()
  if not os.remove(inbox) or not name or not name:match("^review%-[%w_%-]+$") then return end
  local dir = root .. name .. "/"
  local request = io.open(dir .. "request", "rb")
  if not request then return end
  local ok, result = pcall(run, dir, request)
  request:close()
  local reply = io.open(dir .. "pending", "wb")
  if reply then
    reply:write(ok and result or "error " .. tostring(result))
    reply:close()
    os.rename(dir .. "pending", dir .. "reply")
  end
end

dt.control.dispatch(function()
  while not dt.control.ending do
    dt.control.sleep(150)
    poll()
  end
end)
