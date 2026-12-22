-- hum: play a saved copy instead of the stream. The daemon publishes user-data/hum/offline = {video id: file};
-- this runs just before mpv's YouTube hook (priority 10) and, when the video is saved, opens the file instead.
-- The playlist keeps the YouTube link, so the queue, the widget, chapters and skips stay the same.
mp.add_hook("on_load", 9, function()
    local path = mp.get_property("path", "")
    -- only a YouTube link, and its exact 11-character id (not a v= in some other address)
    local host = path:match("^https?://([%w%.-]+)/") or ""
    if not (host == "youtu.be" or host == "youtube.com" or host:match("%.youtube%.com$")) then return end
    local vid = path:match("[?&]v=([%w_-]+)") or path:match("^https?://youtu%.be/([%w_-]+)")
    if not vid or #vid ~= 11 then return end
    local saved = (mp.get_property_native("user-data/hum/offline") or {})[vid]
    if saved and saved ~= "" and mp.get_property("stream-open-filename") == path then
        local f = io.open(saved, "rb")
        local ok = f and f:read(1)                         -- (a file with something in it: not a folder, not empty)
        if f then f:close() end
        if ok then
            mp.msg.info("playing the saved copy: " .. saved)
            mp.set_property("stream-open-filename", saved)
        end
    end
end)
