# services/bedrock.py
import boto3
import json
from botocore.exceptions import ClientError
from config import Config

# Initialize the Bedrock client
bedrock_client = boto3.client(
    service_name='bedrock-runtime',
    aws_access_key_id=Config.AWS_ACCESS_KEY_ID,
    aws_secret_access_key=Config.AWS_SECRET_ACCESS_KEY,
    region_name=Config.AWS_REGION
)

def claude_analysis(prompt):
    try:
        body = json.dumps({
            "prompt": prompt,
            "max_tokens_to_sample": 4000,
            "temperature": 0.7,
            "top_p": 1,
            "stop_sequences": []
        })

        response = bedrock_client.invoke_model(
            modelId="anthropic.claude-3-5-sonnet-20240620-v1:0",
            contentType="application/json",
            accept="application/json",
            body=body
        )

        response_body = json.loads(response.get('body').read())
        return response_body.get('completion')

    except ClientError as e:
        print(f"An error occurred: {e}")
        return None
