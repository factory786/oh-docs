-- Render Mintlify callouts as coloured LaTeX boxes.
--
-- scripts/build-pdf.py converts <Note>, <Warning>, <Tip>, <Info>, and <Check>
-- components into pandoc fenced divs such as:
--
--     ::: {.callout .warning}
--     **Warning:** ...
--     :::
--
-- This filter maps each callout class to a tcolorbox environment defined in
-- the document header (see HEADER_INCLUDES in scripts/build-pdf.py). Every
-- other div is left untouched, so tab, accordion, card, and step blocks render
-- as ordinary Markdown.

local environments = {
  note = "ohnote",
  warning = "ohwarning",
  tip = "ohtip",
  info = "ohinfo",
  check = "ohcheck",
}

-- Cards hold a title and a one-line description. Boxing them keeps the title
-- attached to its description instead of reading as a stray heading.
local plain_boxes = { card = "ohcard" }

local function contains_callout(blocks)
  local found = false
  pandoc.walk_block(pandoc.Div(blocks), {
    Div = function(div)
      if div.classes:includes("callout") then
        found = true
      end
    end,
  })
  return found
end

function Div(div)
  -- Breakable boxes cannot nest, so a card that holds a callout stays plain.
  if div.classes:includes("card") and not contains_callout(div.content) then
    local boxed = pandoc.List({
      pandoc.RawBlock("latex", "\\begin{" .. plain_boxes.card .. "}"),
    })
    boxed:extend(div.content)
    boxed:insert(pandoc.RawBlock("latex", "\\end{" .. plain_boxes.card .. "}"))
    return boxed
  end

  if not div.classes:includes("callout") then
    return nil
  end

  local environment = nil
  for class, name in pairs(environments) do
    if div.classes:includes(class) then
      environment = name
      break
    end
  end

  -- Breakable tcolorboxes cannot be nested, so a callout that contains another
  -- callout is emitted as plain content and the inner one keeps the box.
  if environment == nil or contains_callout(div.content) then
    return nil
  end

  local output = pandoc.List({
    pandoc.RawBlock("latex", "\\begin{" .. environment .. "}"),
  })
  output:extend(div.content)
  output:insert(pandoc.RawBlock("latex", "\\end{" .. environment .. "}"))
  return output
end

-- Let long inline code wrap inside narrow table cells and body text. Pandoc
-- emits \texttt{...} for inline code, and LaTeX will not break such a box on
-- its own, so long URLs and paths overflow the page margin.
local latex_escapes = {
  ["\\"] = "\\textbackslash{}",
  ["{"] = "\\{",
  ["}"] = "\\}",
  ["$"] = "\\$",
  ["&"] = "\\&",
  ["#"] = "\\#",
  ["^"] = "\\^{}",
  ["_"] = "\\_",
  ["%"] = "\\%",
  ["~"] = "\\textasciitilde{}",
}

local break_after = {
  ["/"] = true,
  ["_"] = true,
  ["-"] = true,
  ["."] = true,
}

local function breakable_texttt(text)
  local pieces = {}
  for character in text:gmatch("[%z\1-\127\194-\244][\128-\191]*") do
    pieces[#pieces + 1] = latex_escapes[character] or character
    if break_after[character] then
      pieces[#pieces + 1] = "\\allowbreak{}"
    end
  end
  return "\\texttt{" .. table.concat(pieces) .. "}"
end

function Code(code)
  if #code.text < 12 or not code.text:find("[/_%.:-]") then
    return nil
  end
  return pandoc.RawInline("latex", breakable_texttt(code.text))
end
