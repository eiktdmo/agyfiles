use serde::{Deserialize, Serialize};
use std::collections::HashMap;
use std::path::PathBuf;

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct CommandTemplate {
    pub name: String,
    pub category: String,
    pub template: String,
    pub description: String,
}

pub fn default_templates() -> Vec<CommandTemplate> {
    vec![
        CommandTemplate {
            name: "SLURM Submit".into(),
            category: "HPC".into(),
            template: "sbatch --job-name={{job_name}} --cpus-per-task={{cpus}} {{script}}".into(),
            description: "Submit a batch job to SLURM".into(),
        },
        CommandTemplate {
            name: "Rsync Mirror".into(),
            category: "Sync".into(),
            template: "rsync -avz --progress {{src}} {{dest}}".into(),
            description: "Mirror local/remote directories over SSH".into(),
        },
        CommandTemplate {
            name: "SSH Tunnel".into(),
            category: "SSH".into(),
            template: "ssh -N -L {{local_port}}:127.0.0.1:{{remote_port}} {{host}}".into(),
            description: "Forward a remote port locally".into(),
        },
        CommandTemplate {
            name: "ORCA Run".into(),
            category: "Chem".into(),
            template: "orca {{input}}.inp > {{input}}.out &".into(),
            description: "Launch an ORCA calculation in background".into(),
        },
        CommandTemplate {
            name: "Docker Logs".into(),
            category: "DevOps".into(),
            template: "docker logs -f --tail {{lines}} {{container}}".into(),
            description: "Tail container logs".into(),
        },
    ]
}

pub fn extract_placeholders(template: &str) -> Vec<String> {
    let mut keys = Vec::new();
    let mut rest = template;
    while let Some(start) = rest.find("{{") {
        let after = &rest[start + 2..];
        if let Some(end) = after.find("}}") {
            let key = after[..end].trim().to_string();
            if !key.is_empty() && !keys.contains(&key) {
                keys.push(key);
            }
            rest = &after[end + 2..];
        } else {
            break;
        }
    }
    keys
}

pub fn render_template(template: &str, values: &HashMap<String, String>) -> String {
    let mut out = template.to_string();
    for (k, v) in values {
        out = out.replace(&format!("{{{{{k}}}}}"), v);
    }
    out
}

pub fn templates_config_path() -> Option<PathBuf> {
    let dirs = directories::ProjectDirs::from("", "", "agyfiles")?;
    Some(dirs.config_dir().join("cmd_templates.json"))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_extract_and_render_placeholders() {
        let tpl = "rsync -avz {{src}} {{dest}} && echo {{src}}";
        let keys = extract_placeholders(tpl);
        assert_eq!(keys, vec!["src", "dest"]);
        let mut vals = HashMap::new();
        vals.insert("src".into(), "/a".into());
        vals.insert("dest".into(), "/b".into());
        assert_eq!(render_template(tpl, &vals), "rsync -avz /a /b && echo /a");
    }
}
