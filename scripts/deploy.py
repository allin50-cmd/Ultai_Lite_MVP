import subprocess
import os
import argparse

def deploy_infrastructure():
    """Deploy GCP infrastructure using Terraform"""

    terraform_dir = os.path.join(os.path.dirname(__file__), '..', 'terraform')

    try:
        # Initialize Terraform
        subprocess.run(['terraform', 'init'], check=True, cwd=terraform_dir)

        # Apply configuration
        subprocess.run(['terraform', 'apply', '-auto-approve'], check=True, cwd=terraform_dir)

        print("Infrastructure deployed successfully")

    except subprocess.CalledProcessError as e:
        print(f"Terraform deployment failed: {e}")
        return False

    return True

def setup_ci_cd():
    """Set up Cloud Build triggers"""
    try:
        # Create Cloud Build trigger
        # Note: You might need to adjust --repo-owner and --repo-name
        subprocess.run([
            'gcloud', 'beta', 'builds', 'triggers', 'create', 'github',
            '--name', 'engineerpro-ci-cd',
            '--repo-name', 'engineerpro',
            '--repo-owner', 'your-username',
            '--branch-pattern', '^main$',
            '--build-config', 'cloudbuild.yaml'
        ], check=True)

        print("CI/CD pipeline configured successfully")

    except subprocess.CalledProcessError as e:
        print(f"CI/CD setup failed: {e}")
        return False

    return True

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Deployment scripts for EngineerPro.")
    parser.add_argument('command', choices=['deploy-infra', 'setup-cicd'], help='The command to execute.')

    args = parser.parse_args()

    if args.command == 'deploy-infra':
        deploy_infrastructure()
    elif args.command == 'setup-cicd':
        setup_ci_cd()
