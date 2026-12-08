-- tmux, prefix ctrl+b
rex.bind("ctrl+b>ctrl+b", "pane.send_key", { key = "ctrl+b" })
rex.bind("ctrl+b>g", "pane.split", { direction = "right" })
rex.bind("ctrl+b>shift+g", "pane.split", { direction = "right" })

-- Alacritty sent ESC CR on shift+enter, which is the alt+enter key.
rex.bind("shift+enter", "pane.send_key", { key = "alt+enter" })

-- Fuzzy-pick an open session or project directory, creating/naming or switching to its session.
rex.action{
  name        = "sessionizer",
  title       = "Open Project Session…",
  description = "Switch to an open session or create a named session from a project directory",
  keywords    = "project folder directory switch sessionizer fuzzy session",
  run         = function()
    local home = os.getenv("HOME") or ""
    local candidates = {
      home .. "/dev",
      home .. "/.config",
      home .. "/dev/practice",
    }

    local existing_by_label = {}
    local all_sessions = {}
    local list = rex.call("session.list")
    if list and list.sessions then
      all_sessions = list.sessions
      for _, s in ipairs(all_sessions) do
        existing_by_label[s.label] = s.session_id
      end
    end

    local args = { "find" }
    local found_root = false
    for _, dir in ipairs(candidates) do
      local check = rex.exec({ "test", "-d", dir })
      if check and check.code == 0 then
        table.insert(args, dir)
        found_root = true
      end
    end

    local open_items, dir_items = {}, {}
    local matched_sessions = {}

    if found_root then
      table.insert(args, "-maxdepth")
      table.insert(args, "2")
      table.insert(args, "-type")
      table.insert(args, "d")

      local res = rex.exec(args)
      if res and res.stdout ~= "" then
        local seen = {}
        for line in res.stdout:gmatch("[^\n]+") do
          local dir = line:gsub("/+$", "")
          if dir ~= "" and not seen[dir] then
            seen[dir] = true
            local base = dir:match("([^/]+)$") or dir
            local session_name = base:gsub("%.", "_")
            local subtitle = dir
            if home ~= "" and dir:sub(1, #home) == home then
              subtitle = "~" .. dir:sub(#home + 1)
            end
            local is_open = existing_by_label[session_name] ~= nil
            local item = {
              id       = "dir:" .. dir,
              title    = base,
              subtitle = subtitle,
              icon     = "folder",
              detail   = is_open and "open" or nil,
            }
            if is_open then
              matched_sessions[session_name] = true
              table.insert(open_items, item)
            else
              table.insert(dir_items, item)
            end
          end
        end
      end
    end

    -- Include any open sessions that aren't tied to a scanned directory
    for _, s in ipairs(all_sessions) do
      if not matched_sessions[s.label] then
        table.insert(open_items, {
          id       = "session:" .. s.session_id,
          title    = s.label,
          subtitle = "Open session",
          icon     = "terminal",
          detail   = "open",
        })
      end
    end

    table.sort(open_items, function(a, b) return a.title:lower() < b.title:lower() end)
    table.sort(dir_items, function(a, b) return a.id < b.id end)

    local items = {}
    for _, item in ipairs(open_items) do table.insert(items, item) end
    for _, item in ipairs(dir_items) do table.insert(items, item) end

    local selected = rex.ui.pick{
      title       = "Switch or Open Session",
      placeholder = "Filter sessions and projects…",
      items       = items,
    }
    if not selected then return end

    if selected:sub(1, 8) == "session:" then
      rex.client.queue("session.select", { session_id = selected:sub(9) })
      return
    end

    local dir = selected:sub(5)
    local base = dir:match("([^/]+)$") or dir
    local session_name = base:gsub("%.", "_")

    if existing_by_label[session_name] then
      rex.client.queue("session.select", { session_id = existing_by_label[session_name] })
      return
    end

    local created, err = rex.call("session.create", {
      label = session_name,
      initial_windows = {
        {
          layout = rex.layout.block{
            flavor  = "com.superlogical.terminal.shell",
            options = { cwd = dir },
          },
        },
      },
    })
    if err then error(err, 0) end
    if created and created.session_id then
      rex.client.queue("session.select", { session_id = created.session_id })
    end
  end,
}

rex.bind("cmd+k", "sessionizer")
rex.bind("cmd+n", "sessionizer")
rex.bind("cmd+shift+r", "client.tab.rename")

-- =============================================================================
-- Glass-Box Orchestration (actions, keybinds, JSONL attention log)
-- =============================================================================

local GB_RANK = { blocked = 1, error = 2, done = 3, working = 4, idle = 5 }
local GB_STATE_TAG = { blocked = "BLOCKED", error = "ERROR", done = "DONE", working = "WORK", idle = "IDLE" }
local GB_GENERIC_LABELS = {
  shell = true, zsh = true, ["-zsh"] = true, bash = true, ["-bash"] = true, sh = true,
  fish = true, nu = true, login = true, cat = true, node = true, python = true, python3 = true,
  antigravity = true, agy = true, agyy = true, claude = true, ["claude-code"] = true,
  codex = true, gemini = true, opencode = true, pi = true, working = true, done = true,
  idle = true, blocked = true, error = true, ok = true, ready = true, pane = true, terminal = true,
}

local function gb_trim(s)
  return (tostring(s or "")):gsub("^%s+", ""):gsub("%s+$", "")
end

local function gb_clean_text(s)
  local txt = tostring(s or ""):gsub("[\r\n\t]+", " ")
  txt = txt:gsub("%[([^%]]+)%]%([^%)]+%)", "%1")
  txt = txt:gsub("%*%*", ""):gsub("__", ""):gsub("`", "")
  return gb_trim(txt:gsub("%s+", " "))
end

local function gb_truncate(s, max_chars)
  local str = tostring(s or "")
  if max_chars <= 0 then return "" end
  local count, cut = 0, nil
  for i = 1, #str do
    local b = string.byte(str, i)
    if b < 128 or b >= 192 then
      count = count + 1
      if count == max_chars then cut = i end
      if count > max_chars then
        return gb_trim(str:sub(1, math.max(0, (cut or i) - 1))) .. "…"
      end
    end
  end
  return str
end

local function gb_is_generic(s, tab_name, app)
  local low = gb_trim(s):lower()
  if low == "" or GB_GENERIC_LABELS[low] then return true end
  if tab_name and tab_name ~= "" and low == gb_trim(tab_name):lower() then return true end
  local prefix, rest = low:match("^([^:]+):%s*(.+)$")
  if prefix and rest then
    local app_low = gb_trim(app):lower()
    if (GB_GENERIC_LABELS[prefix] or (app_low ~= "" and prefix == app_low))
      and (GB_GENERIC_LABELS[rest] or rest == prefix) then
      return true
    end
  end
  return false
end

local function gb_short_cwd(raw, home)
  local p = gb_trim(raw)
  if p == "" then return "" end
  if p:sub(1, 7) == "file://" then
    p = p:gsub("^file://[^/]*", "")
    p = p:gsub("%%20", " ")
  end
  p = p:gsub("/+$", "")
  if p == "" then return "/" end
  local wt = p:match("([^/]+%.worktrees/[^/]+)$")
  if wt then return wt end
  local h = gb_trim(home):gsub("/+$", "")
  if h == "" then h = gb_trim(os.getenv("HOME")):gsub("/+$", "") end
  if h ~= "" then
    if p == h then return "~" end
    if p:sub(1, #h + 1) == h .. "/" then p = "~" .. p:sub(#h + 1) end
  end
  local a, b = p:match("([^/]+)/([^/]+)$")
  if a and b and a ~= "~" then return a .. "/" .. b end
  return p
end

local function gb_last_terminal_line(session_id, block_id, tab_name, app)
  local fmt = rex.call("block.method", {
    session_id = session_id, block_id = block_id, method = "format",
    args = { format = "text", trim = true, unwrap = true, max_bytes = 4096 },
  })
  local text = (type(fmt) == "table" and fmt.content) or ""
  if type(fmt) == "table" and fmt.id ~= nil and type(fmt.total) == "number" and fmt.total > 4096 then
    local blob = rex.call("block.method", {
      session_id = session_id, block_id = block_id, method = "blob_read",
      args = { id = fmt.id, offset = math.max(0, fmt.total - 4096), max_bytes = 4096 },
    })
    if type(blob) == "table" and type(blob.data) == "string" and blob.data ~= "" then text = blob.data end
  end
  local lines = {}
  for ln in tostring(text):gmatch("[^\r\n]+") do table.insert(lines, ln) end
  for i = #lines, 1, -1 do
    local cleaned = gb_clean_text(lines[i]):gsub("^[•●○>%-%*]%s*", "")
    if cleaned:match("%w") and not cleaned:lower():match("^%? for shortcuts")
      and not gb_is_generic(cleaned, tab_name, app) then
      return cleaned
    end
  end
  return ""
end

local function gb_pick_subheading(p, tab_name, fetch_line)
  local msg = gb_clean_text(p.msg)
  if not gb_is_generic(msg, tab_name, p.app) then return msg end
  for _, cand in ipairs({ p.status_title, p.term_title }) do
    local cleaned = gb_clean_text(cand)
    if not gb_is_generic(cleaned, tab_name, p.app) then return cleaned end
  end
  local short_dir = gb_short_cwd(p.cwd, p.home)
  if short_dir ~= "" then
    return p.kind ~= "" and (p.kind .. " · " .. short_dir) or short_dir
  end
  if fetch_line then
    local line = gb_last_terminal_line(p.session_id, p.block_id, tab_name, p.app)
    if line ~= "" then
      return p.kind ~= "" and (p.kind .. " · " .. line) or line
    end
  end
  if p.kind ~= "" then return p.kind end
  if not gb_is_generic(p.app) then return p.app end
  return p.state
end

local function gb_best_record(records)
  local best = nil
  local best_rank = 99
  for _, r in ipairs(records or {}) do
    local rank = GB_RANK[r.state or "idle"] or 5
    if not best or rank < best_rank or (rank == best_rank and (r.updated_at or "") < (best.updated_at or "")) then
      best, best_rank = r, rank
    end
  end
  return best, best_rank
end

local function gb_collect_panes(opts)
  local with_context = opts and opts.with_context
  local sl = rex.call("session.list")
  local panes = {}
  for _, s in ipairs((sl and sl.sessions) or {}) do
    local view = rex.call("session.view", { session_id = s.session_id })
    for _, w in ipairs((view and view.windows) or {}) do
      local win_blocks = {}
      for _, layer in ipairs(w.layers or {}) do
        for _, b in ipairs(layer.blocks or {}) do
          if b.creator_name == "com.superlogical.terminal" then
            table.insert(win_blocks, b)
          end
        end
      end
      for _, b in ipairs(win_blocks) do
        local ps = rex.call("block.method", {
          session_id = s.session_id, block_id = b.block_id, method = "program_status", args = {},
        })
        local rec, rank = gb_best_record(ps and ps.records)
        local msg = (rec and rec.msg) or ""
        local status_title = (rec and rec.title) or ""
        local app = (rec and (rec.effective_app or rec.app)) or ""
        local tab = gb_trim(w.label) ~= "" and gb_trim(w.label) or gb_trim(b.label)
        local term_title, cwd, home = "", "", ""
        if with_context and gb_is_generic(gb_clean_text(msg), tab, app) then
          local tit = rex.call("block.method", {
            session_id = s.session_id, block_id = b.block_id, method = "title", args = {},
          })
          term_title = (type(tit) == "table" and tit.title) or ""
          if gb_is_generic(gb_clean_text(status_title), tab, app) and gb_is_generic(gb_clean_text(term_title), tab, app) then
            local pwd = rex.call("block.method", {
              session_id = s.session_id, block_id = b.block_id, method = "pwd", args = {},
            })
            cwd = (type(pwd) == "table" and pwd.pwd) or ""
            local proc = rex.call("block.method", {
              session_id = s.session_id, block_id = b.block_id, method = "process", args = {},
            })
            if type(proc) == "table" then
              home = proc.home or ""
              if cwd == "" then
                cwd = (type(proc.foreground) == "table" and proc.foreground.cwd)
                  or (type(proc.child) == "table" and proc.child.cwd) or ""
              end
            end
          end
        end
        table.insert(panes, {
          session_id = s.session_id,
          session_label = s.label or "",
          window_id = w.window_id,
          window_label = w.label or "",
          window_block_count = #win_blocks,
          block_id = b.block_id,
          block_label = b.label or "",
          state = (rec and rec.state) or "idle",
          kind = (rec and rec.kind) or "",
          app = app,
          msg = msg,
          status_title = status_title,
          term_title = term_title,
          cwd = cwd,
          home = home,
          updated_at = (rec and rec.updated_at) or "",
          rank = rank,
        })
      end
    end
  end
  table.sort(panes, function(a, b)
    if a.rank ~= b.rank then return a.rank < b.rank end
    local ta, tb = a.updated_at ~= "" and a.updated_at or "9", b.updated_at ~= "" and b.updated_at or "9"
    if ta ~= tb then return ta < tb end
    if a.window_label ~= b.window_label then return a.window_label < b.window_label end
    return a.block_id < b.block_id
  end)
  return panes
end

local function gb_build_attention_items(panes, fetch_line)
  local sessions, session_count = {}, 0
  for _, p in ipairs(panes) do
    if p.session_id and not sessions[p.session_id] then
      sessions[p.session_id] = true
      session_count = session_count + 1
    end
  end
  local items, by_id = {}, {}
  for _, p in ipairs(panes) do
    local id = p.session_id .. "|" .. p.window_id .. "|" .. p.block_id
    by_id[id] = p
    local tag = GB_STATE_TAG[p.state] or string.upper(tostring(p.state or "idle"))
    local tab = gb_trim(p.window_label)
    local bl = gb_trim(p.block_label)
    if tab == "" then tab = (not gb_is_generic(bl)) and bl or "pane" end
    if (p.window_block_count or 1) > 1 and not gb_is_generic(bl, tab, p.app) then
      tab = tab .. " · " .. bl
    end
    local sess_suffix = (session_count > 1 and gb_trim(p.session_label) ~= "")
      and (" (" .. gb_trim(p.session_label) .. ")") or ""
    local sub = gb_pick_subheading(p, tab, fetch_line)
    local detail = (p.kind ~= "" and gb_truncate(p.kind, 12))
      or (p.updated_at ~= "" and p.updated_at:sub(12, 16) or nil)
    table.insert(items, {
      id = id,
      title = gb_truncate(string.format("[%s] %s%s", tag, tab, sess_suffix), 48),
      subtitle = gb_truncate(sub, 64),
      detail = detail,
      icon = "terminal",
    })
  end
  return items, by_id
end

local function gb_focus(ctx, session_id, window_id, block_id)
  if block_id and block_id ~= "" then
    rex.call("session.focus_block", { session_id = session_id, block_id = block_id })
  elseif window_id and window_id ~= "" then
    rex.call("session.focus_window", { session_id = session_id, window_id = window_id })
  end
  if ctx and ctx.client_id then
    rex.client.queue("session.select", { session_id = session_id, window_id = window_id })
  end
end

rex.action{
  name = "glassbox_jump_next_blocked",
  title = "Glass-Box: Jump to Next Blocked",
  category = "Glass-Box",
  keywords = "glassbox blocked error waiting attention jump next",
  run = function(ctx)
    local panes = gb_collect_panes()
    local cands = {}
    for _, want in ipairs({ "blocked", "error" }) do
      for _, p in ipairs(panes) do
        if p.state == want then table.insert(cands, p) end
      end
      if #cands > 0 then break end
    end
    if #cands == 0 then return { jumped = false, reason = "none_blocked" } end
    local target = (ctx and cands[1].block_id == ctx.block_id and #cands > 1) and cands[2] or cands[1]
    gb_focus(ctx, target.session_id, target.window_id, target.block_id)
    return { jumped = true, block_id = target.block_id, window = target.window_label, state = target.state }
  end,
}

rex.action{
  name = "glassbox_pop_to_chief",
  title = "Glass-Box: Pop to Chief",
  category = "Glass-Box",
  keywords = "glassbox chief orchestrator home return focus",
  run = function(ctx)
    local want = (os.getenv("REX_CHIEF_WINDOW") or "chief"):lower()
    local sl = rex.call("session.list")
    local exact, fallback = nil, nil
    for _, s in ipairs((sl and sl.sessions) or {}) do
      local view = rex.call("session.view", { session_id = s.session_id })
      for _, w in ipairs((view and view.windows) or {}) do
        local wl = (w.label or ""):lower()
        local item = { sid = s.session_id, wid = w.window_id, bid = w.focused_block_id }
        if wl == want then exact = item; break end
        if not fallback and (wl:find(want, 1, true) or (s.label or ""):lower() == want) then fallback = item end
      end
      if exact then break end
    end
    local target = exact or fallback
    if not target then return { jumped = false, target = want } end
    gb_focus(ctx, target.sid, target.wid, target.bid)
    return { jumped = true, window_id = target.wid, block_id = target.bid }
  end,
}

rex.action{
  name = "glassbox_list_attention",
  title = "Glass-Box: Attention Inbox…",
  category = "Glass-Box",
  keywords = "glassbox attention list pick status blocked error done",
  args = { dry_run = "boolean?" },
  run = function(ctx, args)
    local panes = gb_collect_panes({ with_context = true })
    if #panes == 0 then return { count = 0, items = {} } end
    local items, by_id = gb_build_attention_items(panes, true)
    if args and args.dry_run then return { count = #items, items = items } end
    local chosen = rex.ui.pick{ title = "Attention Inbox", placeholder = "Filter by state, tab, repo, or status…", items = items }
    if chosen and by_id[chosen] then
      local t = by_id[chosen]
      gb_focus(ctx, t.session_id, t.window_id, t.block_id)
    end
  end,
}

rex.action{
  name = "glassbox_spawn_track",
  title = "Glass-Box: Spawn Track…",
  category = "Glass-Box",
  keywords = "glassbox spawn track window anchor new",
  args = { anchor = "string?", workdir = "string?" },
  run = function(_, args)
    local anchor = (args and args.anchor) or rex.ui.input{
      title = "Spawn Glass-Box Track", placeholder = "TICKET-123 or track-name", confirm = "Open Track",
    }
    if not anchor then return end
    anchor = anchor:gsub("^%s+", ""):gsub("%s+$", "")
    if anchor == "" then return end
    local workdir = (args and args.workdir) or os.getenv("REX_DEFAULT_WORKDIR") or os.getenv("HOME")
    local w, err = rex.session.new_window{
      window_label = anchor,
      layout = rex.layout.block{ flavor = "com.superlogical.terminal.shell", label = anchor, options = { cwd = workdir } },
    }
    if err then error(err, 0) end
    return { anchor = anchor, window_id = w.window_id, block_ids = w.block_ids }
  end,
}

local function gb_window_done(session_id, window_id, wlabel, slabel, active_wid, chief_name, blocks)
  local wl = (wlabel or ""):lower()
  if wl == chief_name or wl:find(chief_name, 1, true) or ((slabel or ""):lower() == chief_name and window_id == active_wid) then
    return false, "chief"
  end
  if #blocks == 0 then return false, "no_blocks" end
  for _, b in ipairs(blocks) do
    if b.creator_name ~= "com.superlogical.terminal" then return false, "non_terminal" end
    local ps = rex.call("block.method", { session_id = session_id, block_id = b.block_id, method = "program_status", args = {} })
    local proc = rex.call("block.method", { session_id = session_id, block_id = b.block_id, method = "process", args = {} })
    local records = (ps and ps.records) or {}
    if #records == 0 then return false, "no_status" end
    for _, r in ipairs(records) do
      if r.state ~= "done" then return false, r.state or "not_done" end
    end
    local le = proc and proc.last_exit
    if type(le) == "table" and le.exit_code ~= nil and le.exit_code ~= 0 then return false, "nonzero_exit" end
    if proc and type(proc.foreground) == "table" and proc.foreground.name then return false, "live_process" end
  end
  return true, nil
end

rex.action{
  name = "glassbox_cleanup_done",
  title = "Glass-Box: Cleanup Done Windows",
  category = "Glass-Box",
  keywords = "glassbox cleanup close done finished windows",
  run = function(ctx)
    local chief_name = (os.getenv("REX_CHIEF_WINDOW") or "chief"):lower()
    if chief_name == "" then chief_name = "chief" end
    local sl = rex.call("session.list")
    local closed, skipped = {}, {}
    for _, s in ipairs((sl and sl.sessions) or {}) do
      local view = rex.call("session.view", { session_id = s.session_id })
      local active_wid = view and view.active_window_id
      for _, w in ipairs((view and view.windows) or {}) do
        local blocks = {}
        local has_caller = false
        for _, layer in ipairs(w.layers or {}) do
          for _, b in ipairs(layer.blocks or {}) do
            table.insert(blocks, b)
            if ctx and ctx.block_id and b.block_id == ctx.block_id then has_caller = true end
          end
        end
        local ok, reason = false, "caller_window"
        if not has_caller then
          ok, reason = gb_window_done(s.session_id, w.window_id, w.label, s.label, active_wid, chief_name, blocks)
        end
        if ok then
          local _, cerr = rex.call("session.close_window", { session_id = s.session_id, window_id = w.window_id, undoable = true })
          if cerr then
            table.insert(skipped, { window = w.label, window_id = w.window_id, reason = cerr })
          else
            table.insert(closed, { window = w.label, window_id = w.window_id })
          end
        else
          table.insert(skipped, { window = w.label, window_id = w.window_id, reason = reason })
        end
      end
    end
    return { closed = closed, skipped = skipped }
  end,
}

local function gb_is_agy_str(val)
  if type(val) ~= "string" or val == "" then return false end
  local lower = string.lower(val)
  local base = lower:match("([^/]+)$") or lower
  return base == "agy" or base == "agyy" or base == "antigravity" or string.find(lower, "antigravity", 1, true) ~= nil
end

local function gb_entry_is_agy(entry)
  if type(entry) ~= "table" then return false end
  return gb_is_agy_str(entry.name)
    or gb_is_agy_str(entry.argv0)
    or gb_is_agy_str(entry.invoked_path)
    or gb_is_agy_str(entry.path)
    or gb_is_agy_str(entry.script)
end

local function gb_block_is_agy(proc, ps)
  if type(proc) == "table" and type(proc.foreground) == "table" then
    return gb_entry_is_agy(proc.foreground)
  end
  for _, rec in ipairs((type(ps) == "table" and ps.records) or {}) do
    if type(rec.owner) == "table" and gb_is_agy_str(rec.owner.name) then return true end
    if rec.state ~= "done" and rec.state ~= "error"
      and (gb_is_agy_str(rec.effective_app) or gb_is_agy_str(rec.app)) then
      return true
    end
  end
  return false
end

rex.action{
  name = "glassbox_agy_rewind",
  title = "Glass-Box: Rewind Agy Turn",
  category = "Glass-Box",
  keywords = "glassbox agy antigravity rewind undo",
  run = function(ctx)
    if not ctx or not ctx.session_id or ctx.session_id == "" or not ctx.block_id or ctx.block_id == "" then
      return { sent = false, reason = "no_focused_block" }
    end
    local proc = rex.call("block.method", {
      session_id = ctx.session_id, block_id = ctx.block_id, method = "process", args = {},
    })
    local ps = rex.call("block.method", {
      session_id = ctx.session_id, block_id = ctx.block_id, method = "program_status", args = {},
    })
    if not gb_block_is_agy(proc, ps) then
      local fg = (type(proc) == "table" and type(proc.foreground) == "table" and proc.foreground.name) or "unknown"
      return { sent = false, reason = "not_agy", foreground = fg }
    end
    local _, werr = rex.call("block.method", {
      session_id = ctx.session_id, block_id = ctx.block_id, method = "write", args = { data = "/rewind" },
    })
    if werr then return { sent = false, reason = werr } end
    rex.exec({ "sleep", "0.1" })
    local _, kerr = rex.call("block.method", {
      session_id = ctx.session_id, block_id = ctx.block_id, method = "write", args = { data = "\r" },
    })
    if kerr then return { sent = false, reason = kerr } end
    return { sent = true, block_id = ctx.block_id }
  end,
}

rex.bind("ctrl+cmd+b", "glassbox_jump_next_blocked")
rex.bind("ctrl+cmd+c", "glassbox_pop_to_chief")
rex.bind("ctrl+cmd+a", "glassbox_list_attention")
rex.bind("ctrl+cmd+t", "glassbox_spawn_track")
rex.bind("ctrl+cmd+x", "glassbox_cleanup_done")
rex.bind("ctrl+cmd+z", "glassbox_agy_rewind")
rex.bind("ctrl+cmd+backspace", "glassbox_agy_rewind")

-- Rex 1.0.1 runs rex.on handlers in `rex do ... --all`; guarding avoids config-load warnings.
if rex.sleep ~= nil and type(rex.on) == "function" then
  local state_dir = (os.getenv("XDG_STATE_HOME") or ((os.getenv("HOME") or "") .. "/.local/state")) .. "/rex"
  rex.exec({ "mkdir", "-p", state_dir })
  local log_path = state_dir .. "/attention.jsonl"
  rex.on("terminal.program_status_changed", function(ctx, ev)
    local rec = ev.record or {}
    local line = rex.json.encode({
      ts = rec.updated_at or os.date("!%Y-%m-%dT%H:%M:%SZ"),
      session_id = ev.session_id or ctx.session_id,
      block_id = ev.block_id or ctx.block_id,
      id = ev.id,
      reason = ev.reason,
      state = rec.state,
      kind = rec.kind,
      app = rec.effective_app or rec.app,
      title = rec.title,
      msg = rec.msg,
    })
    if line then
      local fh = io.open(log_path, "a")
      if fh then fh:write(line .. "\n"); fh:close() end
    end
  end)
end
