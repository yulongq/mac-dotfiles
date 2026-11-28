#!/usr/bin/env ruby
# Static validator for local agent skills. Default mode is offline.

require "open3"
require "optparse"
require "pathname"
require "set"
require "shellwords"
require "timeout"
require "tmpdir"
require "yaml"

options = { scripts: false, host_clis: false }
OptionParser.new do |opts|
  opts.on("--root PATH", "Validate only the skills in PATH") { |value| options[:root] = value }
  opts.on("--scripts", "Run offline shell syntax and isolated script behavior checks") { options[:scripts] = true }
  opts.on("--host-clis", "Run live host CLI contract probes") { options[:host_clis] = true }
  opts.on("--smoke", "Run both --scripts and --host-clis checks") do
    options[:scripts] = true
    options[:host_clis] = true
  end
end.parse!

root = options[:root] ? Pathname.new(options[:root]).expand_path : Pathname.new(__dir__).parent
# The script also runs from its deployed copy (~/.agents/skills/scripts), where
# root names the deployed registry rather than the source. Resolve its owner
# through the default home source or its separate Agent policy source.
unless options[:root]
  begin
    source_path, _stderr, status = Open3.capture3("chezmoi", "source-path", root.to_s)
    unless status.success?
      home_source, _stderr, home_status = Open3.capture3("chezmoi", "execute-template", "{{ .chezmoi.workingTree }}")
      if home_status.success?
        source_path, _stderr, status = Open3.capture3("chezmoi", "--source", File.join(home_source.strip, "agent-policy"), "source-path", root.to_s)
      end
    end
    root = Pathname.new(source_path.strip) if status.success? && !source_path.strip.empty?
  rescue Errno::ENOENT
  end
end
repo = root.parent.parent
errors = []
warnings = []

CLAUDE_CODE_FIELDS = Set[
  "name",
  "description",
  "when_to_use",
  "compatibility",
  "argument-hint",
  "arguments",
  "disable-model-invocation",
  "user-invocable",
  "allowed-tools",
  "disallowed-tools",
  "model",
  "effort",
  "context",
  "background",
  "agent",
  "hooks",
  "paths",
  "shell",
  "license",
  "metadata"
].freeze

# Claude Code auto mode strips these allow rules before matching, so listing
# them in allowed-tools grants nothing in auto mode.
AUTO_MODE_STRIPPED_BASH_PREFIXES = [
  "python", "python3", "python2", "node", "deno", "tsx", "ruby", "perl", "php", "lua",
  "npx", "bunx", "npm run", "yarn run", "pnpm run", "bun run",
  "bash", "sh", "ssh", "zsh", "fish", "eval", "exec", "env", "xargs", "sudo"
].freeze

def auto_mode_stripped_tool?(entry)
  tool = entry.strip
  return true if %w[Bash PowerShell Agent Monitor].include?(tool) || tool.match?(/\A(?:Agent|Monitor)\(.*\)\z/m)
  match = tool.match(/\A(?:Bash|PowerShell)\((.*)\)\z/m)
  return false unless match
  rule = match[1].strip.downcase
  return true if rule.empty? || rule.match?(/\A[\s*]+\z/)
  AUTO_MODE_STRIPPED_BASH_PREFIXES.any? do |prefix|
    next true if [prefix, "#{prefix}:*", "#{prefix} *", "#{prefix}*"].include?(rule)
    next false unless rule.start_with?("#{prefix} -") && rule.end_with?("*")
    rest = rule.delete_prefix("#{prefix} ").chop
    !(prefix.match?(/\Apython[\d.]*\z/) && rest.match?(/\A-m\s+\w+\.[\w.]+(?:\s*:|\s+)\z/))
  end
end

# Keep this list to CLI skills whose instructions depend on current CLI
# behavior, and give every entry an output regex naming the depended-on flags
# or route; an entry that only proves the command exits 0 asserts nothing.
CLI_SMOKE_COMMANDS = [
  ["rex installed guide", %w[rex --autostart=false __internal skill], /(?=.*--focus=false)(?=.*--keep-open)(?=.*program_status|.*block call)/m],
  ["orc Rex window launch", %w[rex window new --help], /(?=.*--focus)(?=.*--keep-open)(?=.*--shell)/m],
  ["orc Rex action targets", %w[rex do --help], /(?=.*--session)(?=.*--block)/m],
  ["context7 global options", %w[ctx7 --help], /--base-url <url>/],
  ["context7 library resolve contract", %w[ctx7 library --help], /(?=.*<name>)(?=.*\[query\])/m],
  ["context7 docs query contract", %w[ctx7 docs --help], /(?=.*<libraryId>)(?=.*<query>)/m],
  ["gh skill install help", %w[gh skill install --help], /(?=.*--agent)(?=.*--allow-hidden-dirs)(?=.*--dir)(?=.*--from-local)(?=.*--scope)/m],
  ["gh skill update help", %w[gh skill update --help], /(?=.*gh skill update \[<skill>\.\.\.\])(?=.*--all)(?=.*--dir)(?=.*--dry-run)(?=.*--unpin)/m],
  ["gh pr merge head guard help", %w[gh pr merge --help], /--match-head-commit/],
  ["gh repo read-file help", %w[gh repo read-file --help], /(?=.*gh repo read-file <path>)(?=.*^\s+--ref string)/m],
  ["gh discussion view paging help", %w[gh discussion view --help], /(?=.*latest replies)(?=.*--after)(?=.*-L, --limit)(?=.*--order)/m],
  ["glab mr list state filters", %w[glab mr list --help], /\A(?!.*--state)(?=.*-A --all)(?=.*-M --merged)(?=.*-c --closed)/m],
  ["glab mr update safe input help", %w[glab mr update --help], /(?=.*--description-file)(?=.*--yes)/m],
  ["glab api placeholder help", %w[glab api --help], /--placeholder <name>=<value>/],
  ["glab mr note reply help", %w[glab mr note create --help], /(?=.*--reply)(?=.*--unique)/m],
  ["glab mr note draft commands", %w[glab mr note draft --help], /(?=.*create)(?=.*update)(?=.*publish)/m],
  ["glab mr note draft publish help", %w[glab mr note draft publish --help], /--yes/],
  ["glab mr note draft delete help", %w[glab mr note draft delete --help], /(?=.*^\s+-y --yes)(?=.*When\s+not\s+running\s+interactively,\s+`--yes`\s+is\s+required)/m],
  ["glab mr approve head guard help", %w[glab mr approve --help], /--sha/],
  ["glab mr merge head guard help", %w[glab mr merge --help], /(?=.*--sha)(?=.*--auto-merge=false)/m],
  ["herdr prompt contract", %w[herdr agent prompt --help], /(?=.*--wait)(?=.*--timeout)(?=.*agent_prompt_stalled)(?=.*does not track turns)/m],
  ["herdr wait-output contract", %w[herdr pane wait-output --help], /(?=.*<--match <TEXT>\|--regex <PATTERN>>)(?=.*including existing output)/m],
  ["herdr split contract", %w[herdr pane split --help], /(?=.*\[PANE_ID\])(?=.*--direction)(?=.*--cwd)(?=.*--no-focus)/m],
  ["herdr tab create contract", %w[herdr tab create --help], /(?=.*--workspace)(?=.*--cwd)(?=.*--label)(?=.*--no-focus)/m],
  ["herdr workspace create contract", %w[herdr workspace create --help], /(?=.*--cwd)(?=.*--label)(?=.*--no-focus)/m],
  ["herdr saved machine routing", %w[herdr --help], /--machine <label-or-id>/],
  ["herdr saved machine status", %w[herdr machine status --help], /(?=.*\[LABEL_OR_ID\])(?=.*--json)(?=.*without prompting for authentication)/m],
  ["herdr saved machine setup", %w[herdr machine add --help], /(?=.*<SSH_TARGET>)(?=.*--label <LABEL>)(?=.*--remote-session <NAME>)/m],
  ["herdr codex sandbox flag", %w[codex --help], /(?=.*-s, --sandbox)(?=.*read-only)/m],
  ["herdr codex queue contract", %w[codex help queue], /(?=.*--thread <THREAD>)(?=.*--message <TEXT>)(?=.*Session UUID or exact session name)/m],
  ["oracle browser approval wait", %w[oracle --help], /--browser-approval-wait <duration>/],
  ["oracle exact conversation recovery", %w[oracle session --help], /(?=.*--harvest)(?=.*--browser-tab <ref>)/m],
  [
    "oracle current browser dry run",
    [
      "oracle", "--engine", "browser", "--browser-attach-running", "--browser-approval-wait", "30m",
      "--browser-model-strategy", "current", "--browser-capture-provider-native",
      "--dry-run", "summary",
      "--prompt", "Validate the Oracle skill CLI contract.",
      "--file", root.join("oracle/SKILL.md").to_s
    ],
    /(?=.*browser mode \(picker=current;)(?=.*attach to an already-running local Chrome session)(?=.*\b1 files?\b)/m
  ],
  ["sessidx verbs", %w[sessidx --help], /(?=.*^\s+search\s)(?=.*^\s+grep\s)(?=.*^\s+show\s)(?=.*^\s+count\s)(?=.*^\s+sql\s)(?=.*^\s+doctor\s)/m],
  ["sessidx search filters", %w[sessidx search --help], /(?=.*--agent <AGENT>[^\n]*\[possible values: claude, codex, pi\])(?=.*--role)(?=.*--since)(?=.*--until)(?=.*--cwd)(?=.*--session)(?=.*--cursor)/m],
  ["sessidx show context", %w[sessidx show --help], /--around/],
  ["sessidx count options", %w[sessidx count --help], /(?=.*commands, failures, denials, usage, compactions)(?=.*--by)(?=.*--program)/m],
].concat(options[:root] ? [
  ["apply-config scoped apply", %w[chezmoi help apply], /(?=.*--source)(?=.*--exclude)(?=.*--refresh-externals)/m],
  ["apply-config recursive preview", %w[chezmoi help diff], /(?=.*--recursive)(?=.*--exclude)/m],
  ["review-upstreams scoped fetch", %w[git fetch -h], /(?=.*--refmap)(?=.*--no-tags)(?=.*prune)/m],
] : []).freeze

skill_files = Dir.glob(root.join("*/SKILL.md").to_s).sort
source_names = skill_files.map { |path| File.basename(File.dirname(path)) }.to_set
errors << "#{root}: no skills found" if options[:root] && skill_files.empty?
smoke_commands = options[:root] ? CLI_SMOKE_COMMANDS.select { |label, *_| source_names.include?(label.split.first) } : CLI_SMOKE_COMMANDS

def rel(path, base)
  Pathname.new(path).relative_path_from(base).to_s
end

def parse_skill(path)
  text = File.read(path)
  match = text.match(/\A---\n(.*?)\n---\n/m)
  return [nil, text] unless match
  [YAML.safe_load(match[1], permitted_classes: [], aliases: false) || {}, text]
end

skill_files.each do |path|
  frontmatter, text = parse_skill(path)
  label = rel(path, repo)
  unless frontmatter
    errors << "#{label}: missing or malformed YAML frontmatter"
    next
  end

  name = frontmatter["name"].to_s.strip
  desc = frontmatter["description"].to_s.strip
  dir_name = File.basename(File.dirname(path))
  errors << "#{label}: missing name" if name.empty?
  errors << "#{label}: name #{name.inspect} does not match directory #{dir_name.inspect}" unless name.empty? || name == dir_name
  errors << "#{label}: name exceeds 64 chars" if name.length > 64
  errors << "#{label}: missing description" if desc.empty?
  errors << "#{label}: description exceeds 1024 chars" if desc.length > 1024
  errors << "#{label}: description contains XML angle brackets" if desc.match?(/[<>]/)

  frontmatter.each_key do |field|
    warnings << "#{label}: unknown Claude Code frontmatter field #{field.inspect}" unless CLAUDE_CODE_FIELDS.include?(field)
  end
  errors << "#{label}: argument-hint must be a string" if frontmatter.key?("argument-hint") && !frontmatter["argument-hint"].is_a?(String)
  errors << "#{label}: compatibility must be a string of 1 to 500 chars" if frontmatter.key?("compatibility") && (!frontmatter["compatibility"].is_a?(String) || frontmatter["compatibility"].empty? || frontmatter["compatibility"].length > 500)
  errors << "#{label}: context must be fork when set" if frontmatter.key?("context") && frontmatter["context"] != "fork"
  errors << "#{label}: shell must be bash or powershell when set" if frontmatter.key?("shell") && !%w[bash powershell].include?(frontmatter["shell"].to_s)
  %w[disable-model-invocation user-invocable].each do |field|
    errors << "#{label}: #{field} must be boolean" if frontmatter.key?(field) && ![true, false].include?(frontmatter[field])
  end
  raw_tools = frontmatter["allowed-tools"]
  valid_allowed_tools = raw_tools.nil? || raw_tools.is_a?(String) || (raw_tools.is_a?(Array) && raw_tools.all? { |tool| tool.is_a?(String) })
  if !valid_allowed_tools
    errors << "#{label}: allowed-tools must be a string or an array of strings"
  elsif raw_tools
    (raw_tools.is_a?(String) ? raw_tools.scan(/(?:[^\s,(]+(?:\([^)]*\))?)+/) : raw_tools).each do |tool|
      errors << "#{label}: allowed-tools entry #{tool.inspect} is stripped by Claude Code auto mode" if auto_mode_stripped_tool?(tool)
    end
  end

  text.scan(/\[[^\]]+\]\(([^)#][^)]+)\)/).flatten.each do |target|
    next if target.match?(/\A[a-z][a-z0-9+.-]*:/i) || target.start_with?("#")
    target = target.split(/\s+/, 2).first if target.start_with?("<")
    resolved = File.expand_path(target.delete_prefix("<").delete_suffix(">").split("#", 2).first, File.dirname(path))
    errors << "#{label}: missing linked file #{target}" unless File.exist?(resolved)
  end
end

# Catches retired-skill leftovers: each smoke label starts with the skill name.
smoke_commands.each do |smoke_label, _command, _expected_output|
  skill = smoke_label.split(/\s+/).first
  warnings << "CLI_SMOKE_COMMANDS: #{smoke_label.inspect} does not match any known skill" unless source_names.include?(skill)
end

if options[:scripts]
  Dir.glob(root.join("review/scripts/*.sh").to_s).sort.each do |script|
    errors << "#{rel(script, repo)}: bash -n failed" unless system("bash", "-n", script)
  end

  # _lib.sh has two consumers: the bash-shebang helper scripts source it, and
  # agents source it from their zsh Bash tool. Parse checks (-n) cannot catch
  # the zsh runtime-only failures (read-only $status, tied $path, missing
  # shopt), so exercise it in both shells.
  lib = root.join("review/scripts/_lib.sh")
  if lib.exist?
    # exit codes: 0 ordinary or ciphertext candidate, 4 protected, 5 ambiguous
    smoke_cases = {
      ".ENV.local" => 4,
      "apps/web/.env" => 4,
      ".env.local.bak" => 5,
      ".env.development.local" => 5,
      "apps/web/.env.local.example" => 0,
      "deploy/.env.d/.env.local" => 4,
      ".env/certs/server.key" => 5,
      ".env/.bash_history" => 5,
      ".env/id_ed25519" => 5,
      ".env.d/cache/config.local" => 5,
      "apps/web/.env.example" => 0,
      ".env.production.sample" => 0,
      ".env.template" => 0,
      ".ENV.production" => 5,
      ".envrc" => 5,
      ".env/pyvenv.cfg" => 5,
      "apps/web/.env/production.example" => 5,
      ".secrets/.env.local.example" => 5,
      ".secrets/.env.production" => 5,
      ".secrets/.env.example" => 5,
      "server.log" => 0,
      "logs/app.txt" => 0,
      ".zsh_history" => 5,
      ".local/share/fish/fish_history" => 5,
      "certs/server.key" => 5,
      ".secrets/plain.toml" => 5,
      ".secrets/deploy.pub" => 5,
      "identity.pem" => 5,
      ".secrets/seed.asc" => 0,
      "encrypted_private_dot_env.asc" => 0,
      ".env.age" => 0,
      "certificate.crt" => 0,
      ".ssh/config" => 0,
      ".ssh/id_ed25519.pub" => 0,
      ".ssh/.bash_history" => 5,
      ".ssh/agent.sock" => 5,
      "src/app.ts" => 0
    }
    # Ciphertext candidates exit 0 like ordinary paths; only the stderr notice tells them apart.
    ciphertext_cases = Set[".secrets/seed.asc", "encrypted_private_dot_env.asc", ".env.age"]
    %w[bash zsh].each do |shell|
      unless system("which", shell, out: File::NULL, err: File::NULL)
        warnings << "smoke: #{shell} not found, skipped _lib.sh runtime smoke"
        next
      end
      smoke_cases.each do |entry, expected|
        cmd = "source #{lib.to_s.shellescape} && " \
              "printf '%s\\0' #{entry.shellescape} | validate_path_file_nul /dev/stdin"
        _out, err, status = Open3.capture3(shell, "-c", cmd)
        unless status.exitstatus == expected
          errors << "#{rel(lib.to_s, repo)}: #{shell} smoke #{entry.inspect} exited #{status.exitstatus}, expected #{expected}"
        end
        if err.include?("ciphertext candidate") != ciphertext_cases.include?(entry)
          errors << "#{rel(lib.to_s, repo)}: #{shell} smoke #{entry.inspect} ciphertext notice #{ciphertext_cases.include?(entry) ? 'missing' : 'unexpected'}"
        end
      end

      Dir.mktmpdir("review-paths-") do |fixture|
        paths = File.join(fixture, "paths")
        ordinary = File.join(fixture, "ordinary")
        [
          ["slides/Roadmap.key\0", "slides/Roadmap.key\0", 0],
          ["slides/Roadmap.key\0", "slides/roadmap.key\0", 5],
          ["src/.secrets/schema.ts\0", "src/.secrets/schema.ts\0", 0],
          [".env\0", ".env\0", 4],
          [".env.age\0", ".env.age\0", 0],
          [".ENV\n\0", ".ENV\n\0", 0],
          ["slides/Roadmap.key", "slides/Roadmap.key", 0],
          [".env", "", 4],
        ].each do |entries, classifications, expected|
          File.binwrite(paths, entries)
          File.binwrite(ordinary, classifications)
          _out, err, status = Open3.capture3(shell, "-c",
            'source "$1" && validate_path_file_nul "$2" "$3"',
            "review-paths", lib.to_s, paths, ordinary)
          if status.exitstatus != expected
            errors << "#{rel(lib.to_s, repo)}: #{shell} classified #{entries.inspect} exited #{status.exitstatus}, expected #{expected}"
          end
          if entries == ".env.age\0" && !err.include?("ciphertext candidate")
            errors << "#{rel(lib.to_s, repo)}: #{shell} ordinary list suppressed ciphertext classification"
          end
          if expected == 5 && !err.include?("Roadmap.key")
            errors << "#{rel(lib.to_s, repo)}: #{shell} ambiguity lost original path spelling"
          end
        end

        [[File.join(fixture, "missing"), ""], [fixture, ""], [paths, File.join(fixture, "missing")]].each do |input, evidence|
          _out, _err, status = Open3.capture3(shell, "-c",
            'source "$1" && validate_path_file_nul "$2" "$3"',
            "review-paths", lib.to_s, input, evidence)
          errors << "#{rel(lib.to_s, repo)}: #{shell} accepted an invalid classification input" unless status.exitstatus == 2
        end
      end
    end

    Dir.mktmpdir("review-baseline-") do |fixture|
      checkout = File.join(fixture, "repo")
      Dir.mkdir(checkout)
      environment = {
        "HOME" => fixture, "TMPDIR" => fixture,
        "PATH" => "/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin",
        "GIT_CONFIG_NOSYSTEM" => "1", "GIT_CONFIG_GLOBAL" => File::NULL,
        "GIT_AUTHOR_NAME" => "Fixture", "GIT_AUTHOR_EMAIL" => "fixture@example.invalid",
        "GIT_COMMITTER_NAME" => "Fixture", "GIT_COMMITTER_EMAIL" => "fixture@example.invalid"
      }
      git = lambda do |*args|
        out, err, status = Open3.capture3(environment, "git", "-C", checkout, *args, unsetenv_others: true)
        raise "review baseline fixture: #{err}" unless status.success?
        out.strip
      end
      git.call("init", "--quiet")
      subdirectory = File.join(checkout, "slides")
      Dir.mkdir(subdirectory)
      tracked = File.join(subdirectory, "Roadmap.key")
      unrelated = File.join(checkout, "other.txt")
      File.write(tracked, "original\n")
      File.write(unrelated, "original\n")
      git.call("add", "--", "slides/Roadmap.key", "other.txt")
      message = File.join(fixture, "message")
      File.write(message, "Fixture baseline\n")
      head = git.call("commit-tree", git.call("write-tree"), "-F", message)
      git.call("update-ref", "HEAD", head)
      File.write(tracked, "changed\n")
      File.write(File.join(checkout, "notes.history"), "new ordinary data\n")
      File.write(unrelated, "staged\n")
      git.call("add", "--", "other.txt")
      File.write(unrelated, "unstaged\n")
      index = File.binread(File.join(checkout, ".git/index"))
      scope = File.join(fixture, "paths")
      ordinary = File.join(fixture, "ordinary")
      File.binwrite(scope, "slides/Roadmap.key\0notes.history")
      File.binwrite(ordinary, "slides/Roadmap.key\0notes.history")

      %w[bash zsh].each do |shell|
        ["", "../../ordinary"].each do |classifications|
          _out, err, status = Open3.capture3(environment, shell, "-c",
            'source "$1" && validate_working_tree_paths "$2"', "review-paths", lib.to_s, classifications,
            chdir: subdirectory, unsetenv_others: true)
          expected = classifications.empty? ? 5 : 0
          if status.exitstatus != expected
            errors << "#{rel(lib.to_s, repo)}: #{shell} subdirectory classification exited #{status.exitstatus}, expected #{expected}: #{err}"
          end
        end
      end

      baseline_script = root.join("review/scripts/review-fix-baseline.sh").to_s
      baseline, err, status = Open3.capture3(environment, "bash", baseline_script, "../../paths", "../../ordinary",
        chdir: subdirectory, unsetenv_others: true)
      if status.success?
        baseline = baseline.strip
        unless git.call("show", "#{baseline}:slides/Roadmap.key") == "changed" &&
               git.call("show", "#{baseline}:notes.history") == "new ordinary data" &&
               git.call("show", "#{baseline}:other.txt") == "original"
          errors << "#{rel(baseline_script, repo)}: baseline did not preserve only its ordinary scope"
        end
        %w[bash zsh].each do |shell|
          _out, branch_err, branch_status = Open3.capture3(environment, shell, "-c",
            'source "$1" && validate_git_diff_paths "$2" "$3" "$4"',
            "review-paths", lib.to_s, head, baseline, "../../ordinary", chdir: subdirectory, unsetenv_others: true)
          errors << "#{rel(lib.to_s, repo)}: #{shell} branch classification failed: #{branch_err}" unless branch_status.success?
        end
      else
        errors << "#{rel(baseline_script, repo)}: relative scope or classification file failed: #{err}"
      end
      unless File.binread(File.join(checkout, ".git/index")) == index && File.read(tracked) == "changed\n" && File.read(unrelated) == "unstaged\n"
        errors << "#{rel(baseline_script, repo)}: baseline changed the real index or working tree"
      end
    end
  end
end

if options[:host_clis]
  smoke_commands.each do |label, command, expected_output|
    unless system("which", command.first, out: File::NULL, err: File::NULL)
      errors << "smoke: #{command.first} not found, skipped #{label}"
      next
    end
    begin
      out, _err, status = Timeout.timeout(10) { Open3.capture3(*command) }
      if !status.success?
        errors << "smoke: #{label} exited #{status.exitstatus}"
      elsif !out.match?(expected_output)
        errors << "smoke: #{label} did not report the reviewed route"
      end
    rescue Timeout::Error
      errors << "smoke: #{label} timed out after 10s"
    end
  end
end

warnings.uniq.sort.each { |message| warn "WARN: #{message}" }
if errors.empty?
  puts "validate-skills: OK (#{skill_files.length} skill file(s))"
else
  errors.uniq.sort.each { |message| warn "ERROR: #{message}" }
  exit 1
end
